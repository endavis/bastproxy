"""Tests for opt-in catch-up of a missed anchored fire (#1036)."""

import datetime
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

from bastproxy.libs.persistentdict import PersistentDict
from bastproxy.plugins.core.timers.plugin._timers import Timer, TimersPlugin

PID = "plugins.test.a"
KEY = f"{PID}:t"
MODULE_DT = "bastproxy.plugins.core.timers.plugin._timers.datetime.datetime"


def _utc(day: int, hour: int, minute: int = 0, second: int = 0) -> datetime.datetime:
    return datetime.datetime(2030, 1, day, hour, minute, second, tzinfo=datetime.UTC)


def _freeze(monkeypatch: pytest.MonkeyPatch, now: datetime.datetime) -> None:
    class _FakeDatetime(datetime.datetime):
        @classmethod
        def now(cls, tz: Any = None) -> Any:
            return now

    monkeypatch.setattr(MODULE_DT, _FakeDatetime)


def _store(tmp_path: Path) -> PersistentDict:
    return PersistentDict("plugins.core.timers", tmp_path / "catchup.txt", "c")


def _plugin(state: PersistentDict) -> Any:
    stub = MagicMock()
    stub.plugin_id = "plugins.core.timers"
    stub.timer_events = {}
    stub.timer_lookup = {}
    stub.overall_fire_count = 0
    stub.catchup_state = state
    stub._add_timer_internal = lambda t: TimersPlugin._add_timer_internal(stub, t)
    stub._remove_timer_internal = lambda t: TimersPlugin._remove_timer_internal(stub, t)
    stub._catchup_key = TimersPlugin._catchup_key
    stub._apply_catchup = lambda t: TimersPlugin._apply_catchup(stub, t)
    stub._record_catchup_fire = lambda t: TimersPlugin._record_catchup_fire(stub, t)

    def api(name: str) -> Any:
        if name == "libs.api:caller.owner.get":
            return lambda **_kw: PID
        if name == "libs.plugins.loader:plugin.id.is.valid":
            return lambda _plugin_id: True
        if name.endswith(":timer.remove"):
            return lambda n: TimersPlugin._remove_timer_internal(stub, stub.timer_lookup[n])
        return MagicMock()

    stub.api = api
    return stub


def _add(
    monkeypatch: pytest.MonkeyPatch,
    plugin: Any,
    now: datetime.datetime,
    func: Any = None,
    **kwargs: Any,
) -> Timer:
    _freeze(monkeypatch, now)
    kwargs.setdefault("time", "0300")
    kwargs.setdefault("catchup", True)
    timer: Timer | None = TimersPlugin._api_timer_add(
        plugin, "t", func or (lambda: None), 3600, **kwargs
    )
    assert timer is not None
    return timer


def _run_due(monkeypatch: pytest.MonkeyPatch, plugin: Any, now: datetime.datetime) -> None:
    """Run what the 0.2 s check would: every timer scheduled at or before now."""
    _freeze(monkeypatch, now)
    for slot in sorted(plugin.timer_events):
        if slot <= int(now.timestamp()):
            for timer in plugin.timer_events[slot][:]:
                TimersPlugin.execute_timer(plugin, slot, timer)


def test_first_add_does_not_fire_and_seeds_the_store(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    plugin = _plugin(_store(tmp_path))
    now = _utc(1, 12, 30)
    timer = _add(monkeypatch, plugin, now)
    assert timer.next_fire_datetime == _utc(1, 13)
    assert plugin.catchup_state[KEY] == int(now.timestamp())


def test_missed_slot_fires_once_then_returns_to_schedule(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    plugin = _plugin(_store(tmp_path))
    calls: list[int] = []
    _add(monkeypatch, plugin, _utc(1, 12, 30), lambda: calls.append(1))
    plugin.timer_events.clear()
    plugin.timer_lookup.clear()

    back = _utc(1, 15, 30)
    timer = _add(monkeypatch, plugin, back, lambda: calls.append(1))
    assert timer.next_fire_datetime == back
    _run_due(monkeypatch, plugin, back)
    assert calls == [1]
    assert timer.next_fire_datetime == _utc(1, 16)
    assert plugin.catchup_state[KEY] == int(back.timestamp())


def test_many_missed_slots_fire_once(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    plugin = _plugin(_store(tmp_path))
    calls: list[int] = []
    _add(monkeypatch, plugin, _utc(1, 12, 30), lambda: calls.append(1))
    plugin.timer_events.clear()
    plugin.timer_lookup.clear()
    back = _utc(3, 9, 15)
    _add(monkeypatch, plugin, back, lambda: calls.append(1))
    _run_due(monkeypatch, plugin, back)
    assert calls == [1]


def test_restart_after_catchup_does_not_fire_again(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    plugin = _plugin(_store(tmp_path))
    calls: list[int] = []
    _add(monkeypatch, plugin, _utc(1, 12, 30), lambda: calls.append(1))
    plugin.timer_events.clear()
    plugin.timer_lookup.clear()
    back = _utc(1, 15, 30)
    _add(monkeypatch, plugin, back, lambda: calls.append(1))
    _run_due(monkeypatch, plugin, back)
    plugin.timer_events.clear()
    plugin.timer_lookup.clear()
    again = back + datetime.timedelta(minutes=10)
    timer = _add(monkeypatch, plugin, again, lambda: calls.append(1))
    assert timer.next_fire_datetime == _utc(1, 16)
    _run_due(monkeypatch, plugin, again)
    assert calls == [1]


def test_nothing_missed_does_not_fire(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    plugin = _plugin(_store(tmp_path))
    _add(monkeypatch, plugin, _utc(1, 12, 30))
    plugin.timer_events.clear()
    plugin.timer_lookup.clear()
    timer = _add(monkeypatch, plugin, _utc(1, 12, 45))
    assert timer.next_fire_datetime == _utc(1, 13)


def test_state_persists_across_a_new_store(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    first = _store(tmp_path)
    plugin = _plugin(first)
    _add(monkeypatch, plugin, _utc(1, 12, 30))
    first.sync()
    reopened = _plugin(_store(tmp_path))
    timer = _add(monkeypatch, reopened, _utc(1, 15, 30))
    assert timer.next_fire_datetime == _utc(1, 15, 30)


def test_a_fire_that_raises_is_still_recorded(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    plugin = _plugin(_store(tmp_path))

    def boom() -> None:
        raise RuntimeError("boom")

    timer = _add(monkeypatch, plugin, _utc(1, 12, 30), boom)
    due = timer.next_fire_datetime
    _run_due(monkeypatch, plugin, due)
    assert plugin.catchup_state[KEY] == int(due.timestamp())


def test_disabled_timer_does_not_record(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    plugin = _plugin(_store(tmp_path))
    timer = _add(monkeypatch, plugin, _utc(1, 12, 30), enabled=False)
    seeded = plugin.catchup_state[KEY]
    _run_due(monkeypatch, plugin, timer.next_fire_datetime)
    assert plugin.catchup_state[KEY] == seeded


def test_non_catchup_timer_never_touches_the_store(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    plugin = _plugin(_store(tmp_path))
    timer = _add(monkeypatch, plugin, _utc(1, 12, 30), catchup=False)
    _run_due(monkeypatch, plugin, timer.next_fire_datetime)
    assert dict(plugin.catchup_state) == {}
