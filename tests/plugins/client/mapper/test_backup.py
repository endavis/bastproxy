"""Tests for the scheduled map backup, its settings and the backup command (#1152)."""

import datetime
import zipfile
from pathlib import Path
from typing import Any

import pytest

from bastproxy.plugins.client.mapper import PLUGIN_DEPENDENCIES
from bastproxy.plugins.client.mapper.plugin._mapper import (
    BACKUP_TIMER,
    DEFAULT_BACKUPS_KEPT,
)
from bastproxy.plugins.core.timers.plugin._timers import TimersPlugin

from ...core.timers.test_timer_catchup import _freeze, _plugin, _run_due, _store, _utc
from .conftest import Harness


class Setup:
    """The mapper harness wired to the real timer code and a fake clock."""

    def __init__(self, harness: Harness, timers: Any, monkeypatch: pytest.MonkeyPatch) -> None:
        self.h = harness
        self.timers = timers
        self.monkeypatch = monkeypatch
        self.added: dict[str, dict[str, Any]] = {}

    def load(self, now: datetime.datetime) -> None:
        """Run the after_load hook at ``now``."""
        _freeze(self.monkeypatch, now)
        self.h.plugin._phook_add_backup_schedule()

    def restart(self) -> None:
        """Forget the timers, keeping the catch-up state, as a proxy restart does."""
        self.timers.timer_events.clear()
        self.timers.timer_lookup.clear()

    def run(self, now: datetime.datetime) -> None:
        """Run the timers due at ``now``."""
        _run_due(self.monkeypatch, self.timers, now)

    def files(self) -> list[str]:
        """The names in the archive directory."""
        archive = Path(self.h.plugin.store.db.database_data_directory) / "archive"
        return sorted(p.name for p in archive.iterdir()) if archive.exists() else []

    def scheduled(self) -> list[str]:
        return [n for n in self.files() if "_scheduled-" in n]


@pytest.fixture
def setup(harness: Harness, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Setup:
    timers = _plugin(_store(tmp_path))
    result = Setup(harness, timers, monkeypatch)
    harness.settings["daily_backup"] = True
    harness.settings["backups_kept"] = DEFAULT_BACKUPS_KEPT
    table = harness.plugin.api.table

    def setting_add(plugin_id: str, name: str, default: Any, kind: type, *a: Any, **k: Any) -> None:
        result.added[name] = {"default": default, "kind": kind, "validator": k.get("validator")}

    table["plugins.core.settings:setting.add"] = setting_add
    table["plugins.core.timers:timer.add"] = lambda *a, **k: TimersPlugin._api_timer_add(
        timers, *a, **k
    )
    table["plugins.core.timers:timer.toggle"] = lambda *a, **k: TimersPlugin._api_timer_toggle(
        timers, *a, **k
    )
    return result


def _name(day: int, hour: int = 9, minute: int = 0) -> str:
    return f"map_scheduled-203001{day:02d}-{hour:02d}{minute:02d}00.sqlite.zip"


def test_first_load_takes_no_backup_and_the_slot_takes_one(setup: Setup) -> None:
    """The first load only records the time; the 09:00 slot takes one backup."""
    setup.load(_utc(1, 12, 30))
    setup.run(_utc(1, 12, 30))
    assert setup.files() == []
    setup.run(_utc(2, 8, 59))
    assert setup.files() == []
    setup.run(_utc(2, 9, 0))
    assert setup.files() == [_name(2)]
    assert zipfile.is_zipfile(Path(setup.h.plugin.store.backup_path("scheduled-20300102-090000")))


def test_five_daily_slots_keep_the_newest_three(setup: Setup) -> None:
    """With backups_kept 3 only the newest three scheduled backups remain."""
    setup.h.settings["backups_kept"] = 3
    setup.load(_utc(1, 12, 30))
    for day in range(2, 7):
        setup.run(_utc(day, 9, 0))
    assert setup.scheduled() == [_name(4), _name(5), _name(6)]


def test_scheduled_pruning_leaves_other_backups(setup: Setup) -> None:
    """A manual and a purge backup are not counted or deleted by the schedule."""
    setup.h.settings["backups_kept"] = 1
    setup.load(_utc(1, 12, 30))
    store = setup.h.plugin.store
    assert store.backup("manual-20300101-000000") is not None
    assert store.backup("before-purge-20300101-000000") is not None
    for day in range(2, 5):
        setup.run(_utc(day, 9, 0))
    assert setup.files() == [
        "map_before-purge-20300101-000000.sqlite.zip",
        "map_manual-20300101-000000.sqlite.zip",
        _name(4),
    ]


def test_a_missed_slot_is_caught_up_once(setup: Setup) -> None:
    """A slot missed while the proxy was down backs up once, and not again the same day."""
    setup.load(_utc(1, 12, 30))
    setup.restart()
    setup.load(_utc(3, 10, 15))
    setup.run(_utc(3, 10, 15))
    assert setup.files() == [_name(3, 10, 15)]
    setup.restart()
    setup.load(_utc(3, 10, 45))
    setup.run(_utc(3, 10, 45))
    assert setup.files() == [_name(3, 10, 15)]


def test_a_reload_the_same_day_does_not_repeat_the_backup(setup: Setup) -> None:
    """Removing and adding the timer again after a fire takes no second backup."""
    setup.load(_utc(1, 12, 30))
    setup.run(_utc(2, 9, 0))
    setup.restart()
    setup.load(_utc(2, 9, 30))
    setup.run(_utc(2, 9, 30))
    assert setup.files() == [_name(2)]


def test_the_timer_is_disabled_when_the_stored_setting_is_off(setup: Setup) -> None:
    """The timer is added with enabled False and nothing fires."""
    setup.h.settings["daily_backup"] = False
    setup.load(_utc(1, 12, 30))
    assert setup.timers.timer_lookup[BACKUP_TIMER].enabled is False
    setup.run(_utc(2, 9, 0))
    assert setup.files() == []


def test_turning_the_schedule_on_waits_for_the_next_slot(setup: Setup) -> None:
    """The setting event toggles the timer; the slot that passed while off is not repaid."""
    setup.h.settings["daily_backup"] = False
    setup.load(_utc(1, 12, 30))
    setup.run(_utc(2, 9, 0))
    setup.h.settings["daily_backup"] = True
    _freeze(setup.monkeypatch, _utc(2, 9, 30))
    setup.h.plugin._eventcb_daily_backup_modified()
    assert setup.timers.timer_lookup[BACKUP_TIMER].enabled is True
    setup.run(_utc(2, 9, 30))
    assert setup.files() == []
    setup.run(_utc(3, 8, 59))
    assert setup.files() == []
    setup.run(_utc(3, 9, 0))
    assert setup.files() == [_name(3)]
    setup.h.settings["daily_backup"] = False
    setup.h.plugin._eventcb_daily_backup_modified()
    setup.run(_utc(4, 9, 0))
    assert setup.files() == [_name(3)]


def test_a_failed_scheduled_backup_is_logged_and_deletes_nothing(
    setup: Setup, caplog: pytest.LogCaptureFixture
) -> None:
    """A backup that fails is logged, prunes nothing and the next day works."""
    setup.h.settings["backups_kept"] = 1
    setup.load(_utc(1, 12, 30))
    setup.run(_utc(2, 9, 0))
    store = setup.h.plugin.store
    real = store.backup
    store.backup = lambda name: None
    with caplog.at_level("ERROR"):
        setup.run(_utc(3, 9, 0))
    assert setup.files() == [_name(2)]
    assert "scheduled map backup failed" in caplog.text
    store.backup = real
    setup.run(_utc(4, 9, 0))
    assert setup.files() == [_name(4)]


def test_an_error_in_the_backup_does_not_raise(
    setup: Setup, caplog: pytest.LogCaptureFixture
) -> None:
    """Even an unexpected exception is logged, not raised."""
    setup.load(_utc(1, 12, 30))

    def boom(*_a: Any) -> None:
        raise RuntimeError("boom")

    setup.h.plugin.store.backup_unique = boom
    with caplog.at_level("ERROR"):
        setup.run(_utc(2, 9, 0))
    assert "scheduled map backup failed" in caplog.text


def test_the_settings_defaults_and_validator(setup: Setup) -> None:
    """daily_backup is True and backups_kept is 7; backups_kept refuses 0, -1 and True."""
    setup.load(_utc(1, 12, 30))
    assert setup.added["daily_backup"]["default"] is True
    assert setup.added["daily_backup"]["kind"] is bool
    assert setup.added["backups_kept"]["default"] == 7
    assert setup.added["backups_kept"]["kind"] is int
    validator = setup.added["backups_kept"]["validator"]
    assert validator(0)
    assert validator(-1)
    assert validator(True)
    assert validator(1) == ""


def test_the_command_backs_up_now_without_pruning(setup: Setup) -> None:
    """backup replies with the path of a manual zip and deletes nothing."""
    setup.h.settings["backups_kept"] = 1
    setup.load(_utc(1, 12, 30))
    setup.run(_utc(2, 9, 0))
    setup.run(_utc(3, 9, 0))
    _freeze(setup.monkeypatch, _utc(3, 12, 0))
    result = setup.h.plugin._command_backup()
    assert result.success is True
    message = result.message if isinstance(result.message, str) else "\n".join(result.message)
    path = Path(message.removeprefix("backup: "))
    assert path.is_file()
    assert path.name == "map_manual-20300103-120000.sqlite.zip"
    assert setup.files() == [path.name, _name(3)]


def test_the_command_reports_a_failed_backup(setup: Setup) -> None:
    """backup gives success False and the failure text when the store returns None."""
    setup.h.plugin.store.backup = lambda name: None
    result = setup.h.plugin._command_backup()
    assert result.success is False
    assert result.message == ["the map database could not be backed up, see the log"]


def test_the_plugin_depends_on_the_timers_plugin() -> None:
    assert "plugins.core.timers" in PLUGIN_DEPENDENCIES
