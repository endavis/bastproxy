"""Tests for the ``run`` provider on the mapper plugin, on the made-up test map (#1224)."""

from typing import Any

import pytest

from bastproxy.plugins.client.mapper.libs._walk import GotoTarget
from bastproxy.plugins.client.mapper.plugin._mapper import MapperPlugin
from bastproxy.plugins.core.commands import CommandResult
from bastproxy.plugins.core.web.libs._request import RequestTable

from .conftest import Harness

GAME = "plugins.test.game"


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
    """The test map with ``run`` accepted as a provider and a game that sends paths itself."""
    p = test_map.plugin
    raised = Raised(test_map)

    def changed(_owner: str, name: str) -> bool:
        raised.names.append(name)
        return True

    p.api.table["plugins.core.web:web.provider.changed.raise"] = changed
    p.web_providers = {"run"}
    p._api_movement_register("g", lambda steps: ["run " + "".join(s["dir"] for s in steps)])
    p.current_room = "A"
    return raised


def _command(h: Harness, name: str, **args: Any) -> CommandResult:
    defaults: dict[str, dict[str, Any]] = {
        "goto": {"noportals": False},
        "walkto": {"noportals": False},
        "next": {"index": None, "noportals": False},
    }
    h.args = {**defaults.get(name, {}), **args}
    result = getattr(h.plugin, f"_command_{name}")()
    assert isinstance(result, CommandResult)
    return result


def _running(h: Harness, running: bool) -> bool:
    result: bool = h.plugin._api_character_running_set(GAME, running)
    return result


# --- each source of a run gives one new id ---


def test_goto_command(runs: Raised) -> None:
    _command(runs.h, "goto", uid="C")
    assert runs.count == 1
    assert runs.id is not None


def test_goto_start_api(runs: Raised) -> None:
    assert runs.h.plugin._api_goto_start("C") is True
    assert runs.count == 1


def test_walkto_command(runs: Raised) -> None:
    _command(runs.h, "walkto", uid="C")
    assert runs.count == 1


def test_next_command(runs: Raised) -> None:
    runs.h.plugin.last_find = ["C"]
    _command(runs.h, "next")
    assert runs.count == 1


def test_walk_start_api(runs: Raised) -> None:
    assert runs.h.plugin._api_walk_start("C") is True
    assert runs.count == 1


def test_walk_restart_api(runs: Raised) -> None:
    p = runs.h.plugin
    p._api_walk_start("C")
    p._api_walk_clear()
    assert runs.count == 1
    assert p._api_walk_restart() is True
    assert runs.count == 2


def test_resume_of_a_goto(runs: Raised) -> None:
    p = runs.h.plugin
    _command(runs.h, "goto", uid="C")
    p._api_room_current_set("B")
    _command(runs.h, "resume")
    assert runs.count == 2


def test_resume_of_a_stopped_walk(runs: Raised) -> None:
    p = runs.h.plugin
    _command(runs.h, "walkto", uid="C")
    p._api_walk_clear()
    _command(runs.h, "resume")
    assert runs.count == 2


class Registry:
    """Stands in for ``web.request.add``."""

    def __init__(self) -> None:
        self.table = RequestTable()

    def add(self, owner: str, name: str, handler: Any, *, view_only: bool = False) -> str:
        return self.table.add(owner, name, handler, view_only=view_only)


def _request(reg: Registry, name: str, **data: Any) -> dict[str, Any]:
    handler: Any = reg.table.get(f"client.mapper.{name}").handler  # type: ignore[union-attr]
    result: dict[str, Any] = handler(data, {"view_only": False, "connection": "c1"})
    return result


def test_web_requests_goto_and_walkto(runs: Raised) -> None:
    p = runs.h.plugin
    reg = Registry()
    p.api.table["plugins.core.web:web.request.add"] = reg.add
    MapperPlugin._phook_add_web_requests(p)
    assert _request(reg, "goto", uid="C")["ok"] is True
    assert runs.count == 1
    p._api_room_current_set("A")
    assert _request(reg, "walkto", uid="C")["ok"] is True
    assert runs.count == 2


# --- no new id ---


def test_no_path_fails_and_moves_nothing(runs: Raised) -> None:
    _command(runs.h, "goto", uid="nowhere")
    _command(runs.h, "walkto", uid="nowhere")
    assert runs.count == 0
    assert runs.id is None


def test_a_failed_search_and_a_move_during_the_search(runs: Raised) -> None:
    p = runs.h.plugin
    result = type("R", (), {"steps": [object()]})()
    p._goto_found("A", "C", True, True, None, RuntimeError("boom"))
    p._goto_found("B", "C", True, True, result, None)
    p._walk_found(p._search_token, "start", "A", "C", False, None, RuntimeError("boom"))
    assert runs.count == 0


def test_goto_to_the_current_room(runs: Raised) -> None:
    _command(runs.h, "goto", uid="A")
    assert runs.count == 0


def test_walk_to_the_current_room_still_raises_its_events(runs: Raised) -> None:
    _command(runs.h, "walkto", uid="A")
    assert runs.count == 0
    assert runs.h.names().count("walk_started") == 1
    assert runs.h.names().count("walk_done") == 1


def test_a_later_walk_step_and_a_reroute_and_a_detour(runs: Raised) -> None:
    p = runs.h.plugin
    _command(runs.h, "walkto", uid="D")
    assert runs.count == 1
    p._api_room_current_set("B")
    assert runs.count == 1
    # an unexpected room reroutes the same walk
    p._api_room_current_set("F")
    assert p._api_walk_get()["reroutes"] == 1
    assert runs.count == 1
    # a refused step makes a detour
    p._api_room_current_set("A")
    assert p._api_walk_refusal_set("closed", "open n") is True
    assert p._api_walk_refusal_set("closed", "open n") is True
    assert p._api_walk_get()["blocked"] == [("A", "n")]
    assert runs.count == 1


# --- game reports ---


def test_one_goto_with_one_running_report_is_one_run(runs: Raised) -> None:
    _command(runs.h, "goto", uid="C")
    assert _running(runs.h, True) is False
    assert runs.count == 1
    _running(runs.h, False)
    assert runs.count == 1


def test_a_second_segment_of_a_goto_is_one_more(runs: Raised) -> None:
    _command(runs.h, "goto", uid="C")
    _running(runs.h, True)
    _running(runs.h, False)
    assert _running(runs.h, True) is True
    assert runs.count == 2


def test_goto_blocked_half_way_then_a_typed_run_is_reported(runs: Raised) -> None:
    _command(runs.h, "goto", uid="C")
    _running(runs.h, True)
    _running(runs.h, False)
    first = runs.id
    assert _running(runs.h, True) is True
    assert runs.id != first


def test_stop_then_a_typed_run_is_reported(runs: Raised) -> None:
    _command(runs.h, "goto", uid="C")
    _command(runs.h, "stop")
    assert runs.h.plugin.goto_target is None
    assert _running(runs.h, True) is True
    assert runs.count == 2


def test_a_typed_run_with_no_mapper_run_is_reported(runs: Raised) -> None:
    assert _running(runs.h, True) is True
    assert runs.count == 1
    assert _running(runs.h, True) is False
    assert runs.count == 1


def test_running_already_true_when_a_goto_starts(runs: Raised) -> None:
    _running(runs.h, True)
    assert runs.count == 1
    _command(runs.h, "goto", uid="C")
    assert runs.count == 2
    _running(runs.h, False)
    assert _running(runs.h, True) is False
    assert runs.count == 2


def test_a_new_goto_during_an_older_one(runs: Raised) -> None:
    p = runs.h.plugin
    _command(runs.h, "goto", uid="C")
    _command(runs.h, "goto", uid="D")
    assert runs.count == 2
    assert p.goto_target == GotoTarget("D")
    assert _running(runs.h, True) is False
    assert runs.count == 2


def test_a_goto_search_that_is_pending_absorbs_nothing(runs: Raised) -> None:
    """Until the path is sent nothing is counted, and the running report is a typed run."""
    p = runs.h.plugin
    p._goto_pending = 1
    assert _running(runs.h, True) is True
    assert runs.count == 1


def test_disconnect_while_running(runs: Raised) -> None:
    _running(runs.h, True)
    before = runs.count
    runs.h.plugin._eventcb_disconnect()
    assert runs.count == before
    assert _running(runs.h, True) is True
    assert runs.count == before + 1


def test_the_owner_unloading_while_running(runs: Raised) -> None:
    p = runs.h.plugin
    _running(runs.h, True)
    before = runs.count
    p.api.table["plugins.core.events:event.current.record.get"] = lambda: {"plugin_id": GAME}
    p._eventcb_plugin_unloaded()
    assert runs.count == before
    assert p._api_character_running_set("plugins.test.other", True) is True


def test_another_plugin_unloading_changes_nothing(runs: Raised) -> None:
    p = runs.h.plugin
    _running(runs.h, True)
    p.api.table["plugins.core.events:event.current.record.get"] = lambda: {
        "plugin_id": "plugins.test.other"
    }
    p._eventcb_plugin_unloaded()
    assert _running(runs.h, True) is False


def test_running_set_returns_true_only_for_a_new_run(runs: Raised) -> None:
    assert _running(runs.h, True) is True
    assert _running(runs.h, True) is False
    assert _running(runs.h, False) is False
    assert _running(runs.h, True) is True


def test_a_refused_provider_is_never_raised(runs: Raised) -> None:
    p = runs.h.plugin
    p.web_providers = set()
    _command(runs.h, "goto", uid="C")
    _running(runs.h, False)
    _running(runs.h, True)
    assert runs.count == 0
    assert runs.id is not None


def test_the_provider_is_null_until_the_first_run(runs: Raised) -> None:
    assert runs.h.plugin._provider_run() is None
    _command(runs.h, "goto", uid="C")
    assert runs.h.plugin._provider_run() == {"id": runs.id}
