"""Tests for a goto that is one run when a plugin reports its end, on the test map (#1226)."""

from typing import Any

import pytest

from bastproxy.plugins.client.mapper.libs._runs import Runs
from bastproxy.plugins.core.commands import CommandResult

from .conftest import Harness

GAME = "plugins.test.game"
REPORTER = "plugins.test.reporter"


class Raised:
    """What the mapper raised for the ``run`` provider."""

    def __init__(self, h: Harness) -> None:
        self.h = h
        self.names: list[str] = []

    @property
    def count(self) -> int:
        return len(self.names)

    @property
    def id(self) -> str | None:
        data = self.h.plugin._provider_run()
        return None if data is None else str(data["id"])


@pytest.fixture
def runs(test_map: Harness) -> Raised:
    """The test map with ``run`` accepted, a movement callback and a plugin that reports ends."""
    p = test_map.plugin
    raised = Raised(test_map)

    def changed(_owner: str, name: str) -> bool:
        raised.names.append(name)
        return True

    p.api.table["plugins.core.web:web.provider.changed.raise"] = changed
    p.web_providers = {"run"}
    p._api_movement_register("g", lambda steps: ["run " + "".join(s["dir"] for s in steps)])
    p._api_goto_end_register(REPORTER)
    p.current_room = "A"
    return raised


def _command(h: Harness, name: str, **args: Any) -> CommandResult:
    defaults: dict[str, dict[str, Any]] = {
        "goto": {"noportals": False},
        "walkto": {"noportals": False},
    }
    h.args = {**defaults.get(name, {}), **args}
    result = getattr(h.plugin, f"_command_{name}")()
    assert isinstance(result, CommandResult)
    return result


def _running(h: Harness, running: bool) -> bool:
    result: bool = h.plugin._api_character_running_set(GAME, running)
    return result


def _end(h: Harness, walk_id: int | None = None, owner: str = REPORTER) -> bool:
    result: bool = h.plugin._api_goto_end_set(
        owner, h.plugin._walk_id if walk_id is None else walk_id
    )
    return result


def _goto(h: Harness, uid: str = "C") -> int:
    h.plugin._api_room_current_set("A")
    _command(h, "goto", uid=uid)
    return int(h.plugin._walk_id)


def _stretches(h: Harness, n: int) -> None:
    for _ in range(n):
        _running(h, True)
        _running(h, False)


def _unload(h: Harness, owner: str) -> None:
    h.plugin.api.table["plugins.core.events:event.current.record.get"] = lambda: {
        "plugin_id": owner
    }
    h.plugin._eventcb_plugin_unloaded()


# --- a goto with a registered plugin ---


def test_three_stretches_are_one_run(runs: Raised) -> None:
    _goto(runs.h)
    first = runs.id
    _stretches(runs.h, 3)
    assert runs.count == 1
    assert runs.id == first


def test_blocked_goto_then_end_then_typed_run(runs: Raised) -> None:
    walk_id = _goto(runs.h)
    _stretches(runs.h, 1)
    first = runs.id
    assert runs.h.plugin.goto_target is not None
    assert _end(runs.h, walk_id) is True
    assert runs.h.plugin.goto_target is not None
    assert _running(runs.h, True) is True
    assert runs.id != first
    assert runs.count == 2


def test_no_running_report_then_end_then_typed_run(runs: Raised) -> None:
    walk_id = _goto(runs.h)
    assert _end(runs.h, walk_id) is True
    assert _running(runs.h, True) is True
    assert runs.count == 2


def test_end_while_running_keeps_that_stretch(runs: Raised) -> None:
    walk_id = _goto(runs.h)
    _running(runs.h, True)
    assert _end(runs.h, walk_id) is True
    assert _running(runs.h, True) is False
    assert runs.count == 1
    _running(runs.h, False)
    assert _running(runs.h, True) is True
    assert runs.count == 2


def test_running_already_true_when_the_goto_starts(runs: Raised) -> None:
    _running(runs.h, True)
    assert runs.count == 1
    walk_id = _goto(runs.h)
    assert runs.count == 2
    _running(runs.h, False)
    assert _running(runs.h, True) is False
    _running(runs.h, False)
    assert _running(runs.h, True) is False
    assert runs.count == 2
    assert _end(runs.h, walk_id) is True


@pytest.mark.parametrize("newest_first", [True, False])
def test_two_gotos_with_late_ends(runs: Raised, newest_first: bool) -> None:
    old = _goto(runs.h)
    new = _goto(runs.h, "D")
    assert new != old
    if newest_first:
        assert _end(runs.h, new) is True
        assert _end(runs.h, old) is False
    else:
        assert _end(runs.h, old) is False
        _stretches(runs.h, 1)
        assert runs.count == 2
        assert _end(runs.h, new) is True
    assert _running(runs.h, True) is True


def test_stop_ends_the_wait(runs: Raised) -> None:
    walk_id = _goto(runs.h)
    _command(runs.h, "stop")
    assert _running(runs.h, True) is True
    assert _end(runs.h, walk_id) is False


def test_stop_after_reaching_the_target_still_ends_the_wait(runs: Raised) -> None:
    walk_id = _goto(runs.h)
    runs.h.plugin.goto_target = None
    result = _command(runs.h, "stop")
    assert result.success is False
    _running(runs.h, False)
    assert _running(runs.h, True) is True
    assert _end(runs.h, walk_id) is False


def test_resume_of_a_goto_is_a_new_run(runs: Raised) -> None:
    old = _goto(runs.h)
    runs.h.plugin._api_room_current_set("B")
    first = runs.id
    _command(runs.h, "resume")
    new = int(runs.h.plugin._walk_id)
    assert new != old
    assert runs.id != first
    assert runs.count == 2
    _stretches(runs.h, 2)
    assert runs.count == 2
    assert _end(runs.h, old) is False
    assert _end(runs.h, new) is True


def test_a_later_goto_with_no_path_keeps_the_wait(runs: Raised) -> None:
    walk_id = _goto(runs.h)
    _command(runs.h, "goto", uid="nowhere")
    _command(runs.h, "walkto", uid="nowhere")
    _stretches(runs.h, 2)
    assert runs.count == 1
    assert _end(runs.h, walk_id) is True


def test_a_walk_replaces_the_wait(runs: Raised) -> None:
    walk_id = _goto(runs.h)
    runs.h.plugin._api_room_current_set("A")
    _command(runs.h, "walkto", uid="D")
    assert runs.count == 2
    assert _end(runs.h, walk_id) is False
    assert _end(runs.h, runs.h.plugin._walk_id) is False


def test_disconnect_ends_the_wait_and_keeps_the_registration(runs: Raised) -> None:
    _goto(runs.h)
    runs.h.plugin._eventcb_disconnect()
    assert _running(runs.h, True) is True
    _running(runs.h, False)
    runs.h.plugin._api_room_current_set("A")
    walk_id = _goto(runs.h)
    _stretches(runs.h, 2)
    assert runs.count == 3
    assert _end(runs.h, walk_id) is True


def test_the_reporter_unloading_ends_the_wait(runs: Raised) -> None:
    walk_id = _goto(runs.h)
    _unload(runs.h, REPORTER)
    assert _running(runs.h, True) is True
    assert _end(runs.h, walk_id) is False


def test_the_reporter_unregistering_ends_the_wait(runs: Raised) -> None:
    _goto(runs.h)
    runs.h.plugin._api_goto_end_unregister(REPORTER)
    assert _running(runs.h, True) is True


def test_another_plugin_unloading_leaves_the_wait(runs: Raised) -> None:
    walk_id = _goto(runs.h)
    _unload(runs.h, "plugins.test.other")
    _stretches(runs.h, 2)
    assert runs.count == 1
    assert _end(runs.h, walk_id) is True


def test_an_empty_command_list_is_still_one_run_until_the_end(runs: Raised) -> None:
    p = runs.h.plugin
    p._api_movement_register("h", lambda steps: [])
    walk_id = _goto(runs.h)
    assert runs.h.mud == []
    _stretches(runs.h, 2)
    assert runs.count == 1
    assert _end(runs.h, walk_id) is True
    assert _running(runs.h, True) is True


def test_an_end_from_inside_the_movement_callback(runs: Raised) -> None:
    p = runs.h.plugin
    results: list[bool] = []

    def callback(steps: list[dict[str, Any]]) -> list[str]:
        results.append(p._api_goto_end_set(REPORTER, steps[0]["walk_id"]))
        return []

    p._api_movement_register("h", callback)
    _goto(runs.h)
    assert results == [False]
    assert "goto_started" in runs.h.names()
    assert _running(runs.h, True) is True
    assert runs.count == 2


def test_repeated_and_unknown_ids_return_false(runs: Raised) -> None:
    walk_id = _goto(runs.h)
    assert _end(runs.h, walk_id) is True
    assert _end(runs.h, walk_id) is False
    assert _end(runs.h, 9999) is False
    assert runs.count == 1


def test_the_end_never_raises_run(runs: Raised) -> None:
    walk_id = _goto(runs.h)
    before = runs.count
    _end(runs.h, walk_id)
    _end(runs.h, walk_id)
    assert runs.count == before


def test_a_goto_with_no_steps_does_not_wait(runs: Raised) -> None:
    runs.h.plugin._api_room_current_set("A")
    _command(runs.h, "goto", uid="A")
    assert runs.count == 0
    assert "goto_started" not in runs.h.names()
    assert _running(runs.h, True) is True
    assert runs.count == 1


# --- a walk with a registered plugin ---


def test_later_reports_and_a_reroute_are_part_of_a_walk(runs: Raised) -> None:
    p = runs.h.plugin
    _command(runs.h, "walkto", uid="D")
    assert runs.count == 1
    _stretches(runs.h, 2)
    p._api_room_current_set("F")
    assert p._api_walk_get()["reroutes"] == 1
    _stretches(runs.h, 1)
    assert runs.count == 1


def test_the_end_does_not_end_a_walk(runs: Raised) -> None:
    p = runs.h.plugin
    _command(runs.h, "walkto", uid="D")
    assert _end(runs.h, p._walk_id) is False
    _stretches(runs.h, 1)
    assert _end(runs.h, p._walk_id) is False
    _stretches(runs.h, 1)
    assert runs.count == 1


def test_a_typed_run_after_a_walk_is_done(runs: Raised) -> None:
    p = runs.h.plugin
    _command(runs.h, "walkto", uid="D")
    for room in ("B", "C", "D"):
        p._api_room_current_set(room)
    assert "walk_done" in runs.h.names()
    _running(runs.h, False)
    assert _running(runs.h, True) is True
    assert runs.count == 2


def test_a_typed_run_after_a_walk_is_stopped(runs: Raised) -> None:
    _command(runs.h, "walkto", uid="D")
    _command(runs.h, "stop")
    assert _running(runs.h, True) is True
    assert runs.count == 2


# --- without a registered plugin ---


@pytest.fixture
def plain(runs: Raised) -> Raised:
    """The same map, with the reporter gone."""
    runs.h.plugin._api_goto_end_unregister(REPORTER)
    return runs


def test_without_a_plugin_each_goto_stretch_counts(plain: Raised) -> None:
    _goto(plain.h)
    _running(plain.h, True)
    _running(plain.h, False)
    assert _running(plain.h, True) is True
    assert plain.count == 2


def test_without_a_plugin_each_walk_stretch_counts(plain: Raised) -> None:
    _command(plain.h, "walkto", uid="D")
    _running(plain.h, True)
    _running(plain.h, False)
    assert _running(plain.h, True) is True
    assert plain.count == 2


def test_an_unregistered_owner_cannot_end_a_goto(runs: Raised) -> None:
    walk_id = _goto(runs.h)
    assert _end(runs.h, walk_id, owner="plugins.test.other") is False
    _stretches(runs.h, 2)
    assert runs.count == 1
    assert _end(runs.h, walk_id) is True


def test_an_unregistered_owner_changes_nothing_without_a_plugin(plain: Raised) -> None:
    walk_id = _goto(plain.h)
    assert _end(plain.h, walk_id) is False
    assert _running(plain.h, True) is False
    _running(plain.h, False)
    assert _running(plain.h, True) is True


def test_registering_in_the_middle_of_a_goto_does_not_wait_for_it(plain: Raised) -> None:
    walk_id = _goto(plain.h)
    plain.h.plugin._api_goto_end_register(REPORTER)
    assert _end(plain.h, walk_id) is False
    _stretches(plain.h, 1)
    assert _running(plain.h, True) is True
    assert plain.count == 2


# --- the rule alone ---


def test_an_end_before_the_start_is_remembered() -> None:
    r = Runs()
    r.register("p")
    assert r.finished("p", 1) is False
    r.started(1)
    assert r.set_running("g", True, moving=True) is True


def test_a_goto_waits_only_when_a_plugin_is_registered() -> None:
    r = Runs()
    r.started(1)
    assert r.set_running("g", True, moving=True) is False
    r.set_running("g", False, moving=True)
    assert r.set_running("g", True, moving=True) is True
    r.register("p")
    r.started(2)
    r.set_running("g", False, moving=True)
    assert r.set_running("g", True, moving=True) is False
    r.set_running("g", False, moving=True)
    assert r.set_running("g", True, moving=False) is False
