"""Tests for anchored time-of-day timer schedules and their validation (#1036)."""

import datetime
from typing import Any
from unittest.mock import MagicMock

import pytest

from bastproxy.plugins.core.timers.plugin._timers import Timer, TimersPlugin

PID = "plugins.test.a"
MODULE_DT = "bastproxy.plugins.core.timers.plugin._timers.datetime.datetime"


def _utc(day: int, hour: int, minute: int = 0, second: int = 0) -> datetime.datetime:
    return datetime.datetime(2030, 1, day, hour, minute, second, tzinfo=datetime.UTC)


def _freeze(monkeypatch: pytest.MonkeyPatch, now: datetime.datetime) -> None:
    class _FakeDatetime(datetime.datetime):
        @classmethod
        def now(cls, tz: Any = None) -> Any:
            return now

    monkeypatch.setattr(MODULE_DT, _FakeDatetime)


def _timer(
    monkeypatch: pytest.MonkeyPatch, now: datetime.datetime, time: str, seconds: int, **kw: Any
) -> Timer:
    _freeze(monkeypatch, now)
    return Timer("t", lambda: None, seconds, PID, time=time, **kw)


@pytest.mark.parametrize(
    ("time", "seconds", "now", "expected"),
    [
        ("0300", 60, _utc(1, 12), _utc(1, 12, 1)),
        ("0000", 14400, _utc(1, 10), _utc(1, 12)),
        ("0000", 14400, _utc(1, 23, 59), _utc(2, 0)),
        ("0000", 14400, _utc(1, 12), _utc(1, 16)),
        ("0300", 3600, _utc(1, 1, 30), _utc(1, 2)),
        ("0300", 25200, _utc(1, 4), _utc(1, 10)),
        ("0300", 25200, _utc(1, 10), _utc(1, 17)),
        # 03:00, 10:00, 17:00, 00:00, then the shorter last gap to the next anchor
        ("0300", 25200, _utc(1, 17), _utc(2, 0)),
        ("0300", 25200, _utc(1, 23), _utc(2, 0)),
        ("0300", 25200, _utc(2, 0), _utc(2, 3)),
        ("0300", 25200, _utc(2, 2, 59, 59), _utc(2, 3)),
        ("0300", 86400, _utc(1, 12), _utc(2, 3)),
        ("0300", 172800, _utc(1, 12), _utc(2, 3)),
        ("0300", 86400, _utc(1, 2), _utc(1, 3)),
        ("0000", 86400, _utc(1, 12), _utc(2, 0)),
    ],
)
def test_first_fire_is_next_anchored_slot(
    monkeypatch: pytest.MonkeyPatch,
    time: str,
    seconds: int,
    now: datetime.datetime,
    expected: datetime.datetime,
) -> None:
    assert _timer(monkeypatch, now, time, seconds).next_fire_datetime == expected


def test_exactly_on_anchor_schedules_the_following_slot(monkeypatch: pytest.MonkeyPatch) -> None:
    timer = _timer(monkeypatch, _utc(1, 3), "0300", 60)
    assert timer.next_fire_datetime == _utc(1, 3, 1)


def test_get_next_fire_is_always_after_now(monkeypatch: pytest.MonkeyPatch) -> None:
    timer = _timer(monkeypatch, _utc(1, 12), "0300", 3600)
    assert timer.get_next_fire(_utc(1, 13)) == _utc(1, 14)
    now = _utc(1, 13, 0, 1)
    assert timer.get_next_fire(now) > now


def test_latest_slot_at_or_before(monkeypatch: pytest.MonkeyPatch) -> None:
    timer = _timer(monkeypatch, _utc(1, 12), "0300", 25200)
    assert timer.latest_slot_at_or_before(_utc(1, 12)) == _utc(1, 10)
    assert timer.latest_slot_at_or_before(_utc(1, 17)) == _utc(1, 17)
    assert timer.latest_slot_at_or_before(_utc(2, 2)) == _utc(2, 0)
    assert timer.latest_slot_at_or_before(_utc(2, 3)) == _utc(2, 3)


def test_execute_timer_reschedules_to_next_anchored_slot(monkeypatch: pytest.MonkeyPatch) -> None:
    timer = _timer(monkeypatch, _utc(1, 12), "0300", 3600)
    due = timer.next_fire_datetime
    assert due == _utc(1, 13)
    stub = MagicMock()
    stub.plugin_id = "plugins.core.timers"
    stub.timer_events = {}
    stub.timer_lookup = {}
    stub.overall_fire_count = 0
    stub._add_timer_internal = lambda t: TimersPlugin._add_timer_internal(stub, t)
    stub._add_timer_internal(timer)
    _freeze(monkeypatch, _utc(1, 13, 0, 2))
    TimersPlugin.execute_timer(stub, int(due.timestamp()), timer)
    assert timer.next_fire_datetime == _utc(1, 14)


def test_onetime_midnight_timer_first_fires_next_midnight(monkeypatch: pytest.MonkeyPatch) -> None:
    timer = _timer(monkeypatch, _utc(1, 18), "0000", 86400, onetime=True)
    assert timer.next_fire_datetime == _utc(2, 0)


def _stub() -> MagicMock:
    stub = MagicMock()
    stub.plugin_id = "plugins.core.timers"
    stub.timer_lookup = {}

    def api(name: str) -> Any:
        if name == "libs.api:caller.owner.get":
            return lambda **_kw: PID
        if name == "libs.plugins.loader:plugin.id.is.valid":
            return lambda _plugin_id: True
        return MagicMock()

    stub.api = api
    return stub


BAD_KWARGS: list[dict[str, Any]] = [
    {"time": "2500"},
    {"time": "1260"},
    {"time": "930"},
    {"time": "12:00"},
    {"time": "abcd"},
    {"time": 1200},
    {"time": ""},
    {"time": "1200", "catchup": "yes"},
    {"catchup": True},
    {"time": "1200", "catchup": True, "onetime": True},
]


@pytest.mark.parametrize("kwargs", BAD_KWARGS)
def test_add_refuses_bad_schedule_arguments(kwargs: dict[str, Any]) -> None:
    stub = _stub()
    assert TimersPlugin._api_timer_add(stub, "t", lambda: None, 60, **kwargs) is None
    stub._add_timer_internal.assert_not_called()


@pytest.mark.parametrize("seconds", [1.5, True, 0, 0.0])
def test_add_refuses_non_int_seconds_with_time(seconds: Any) -> None:
    stub = _stub()
    assert TimersPlugin._api_timer_add(stub, "t", lambda: None, seconds, time="1200") is None
    stub._add_timer_internal.assert_not_called()


def test_refused_add_keeps_existing_timer() -> None:
    stub = _stub()
    existing = Timer("t", lambda: None, 60, PID)
    stub.timer_lookup["t"] = existing
    assert TimersPlugin._api_timer_add(stub, "t", lambda: None, 60, time="2500") is None
    stub._remove_timer_internal.assert_not_called()
    assert stub.timer_lookup["t"] is existing


def test_add_accepts_valid_anchored_timer() -> None:
    stub = _stub()
    timer = TimersPlugin._api_timer_add(stub, "t", lambda: None, 3600, time="0300")
    assert timer is not None
    assert timer.time == "0300"
    assert timer.catchup is False
    stub._apply_catchup.assert_not_called()
