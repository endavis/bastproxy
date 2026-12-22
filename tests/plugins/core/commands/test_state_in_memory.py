"""Typed lines do not write files; the repeat check is in memory; history is saved later (#1129)."""

from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

from bastproxy.libs.persistentdict import PersistentDict
from bastproxy.plugins.core.commands.plugin import _commands
from bastproxy.plugins.core.commands.plugin._commands import CommandsPlugin
from bastproxy.plugins.core.settings.plugin._settings import SettingsPlugin

PID = "plugins.core.commands"
SPAM = 3


def _stub(history_file: Path | None = None) -> MagicMock:
    stub = MagicMock()
    stub.plugin_id = PID
    stub.lastcmd = ""
    stub.cmdcount = 0
    stub.history_dirty = False
    stub.record = {}
    if history_file is not None:
        stub.command_history_dict = PersistentDict(PID, history_file, "c")
        stub.command_history_dict["history"] = []
        stub.command_history_data = stub.command_history_dict["history"]
    else:
        stub.command_history_data = []

    def api(name: str) -> Any:
        if name == "plugins.core.settings:setting.get":
            return lambda _pid, key: {"spamcount": SPAM, "historysize": 50}.get(key, "look")
        if name == "plugins.core.events:event.current.record.get":
            return lambda: stub.record
        raise AssertionError(name)

    stub.api = api
    return stub


def _type(stub: MagicMock, line: str) -> None:
    stub.record = MagicMock()
    stub.record.__getitem__.side_effect = {
        "line": SimpleNamespace(line=line, mask_log=False, internal=False)
    }.__getitem__
    CommandsPlugin.pass_through_command_from_event(stub)
    CommandsPlugin.add_command_to_history(stub, line)


def test_typing_lines_does_not_sync(tmp_path: Path) -> None:
    stub = _stub(tmp_path / "history.txt")
    with (
        patch.object(PersistentDict, "sync") as sync,
        patch.object(_commands, "SendDataDirectlyToMud"),
    ):
        for n in range(25):
            _type(stub, f"line {n}")
    sync.assert_not_called()
    assert stub.history_dirty is True


def test_repeat_check_sends_antispam_at_spamcount() -> None:
    stub = _stub()
    with patch.object(_commands, "SendDataDirectlyToMud") as sender:
        for _ in range(SPAM + 1):
            _type(stub, "north")
        # first line sets lastcmd; the SPAM-th repeat fires and resets
        assert sender.call_count == 1
    assert stub.cmdcount == 0
    assert stub.lastcmd == "north"


def test_lastcmd_and_cmdcount_survive_reload() -> None:
    assert {"lastcmd", "cmdcount"} <= set(_attributes_to_save())


def _attributes_to_save() -> list[str]:
    stub = MagicMock()
    stub.plugin_id = PID
    stub.plugin_info.data_directory = Path("unused")
    with patch.object(_commands, "PersistentDict"):
        CommandsPlugin._phook_init_plugin(stub)
    attrs: list[str] = stub.attributes_to_save_on_reload
    return attrs


def test_history_survives_shutdown_save(tmp_path: Path) -> None:
    file = tmp_path / "history.txt"
    stub = _stub(file)
    with patch.object(_commands, "SendDataDirectlyToMud"):
        _type(stub, "look")
        _type(stub, "north")
    CommandsPlugin._phook_commands_save(stub)
    assert stub.history_dirty is False
    reloaded = PersistentDict(PID, file, "c")
    assert reloaded["history"] == ["look", "north"]


def test_save_without_changes_does_not_sync() -> None:
    stub = _stub()
    CommandsPlugin._phook_commands_save(stub)
    stub.command_history_dict.sync.assert_not_called()


def test_clear_history_persists(tmp_path: Path) -> None:
    file = tmp_path / "history.txt"
    stub = _stub(file)
    with patch.object(_commands, "SendDataDirectlyToMud"):
        _type(stub, "look")
    CommandsPlugin._phook_commands_save(stub)
    stub.api = lambda _name: lambda: {"clear": True}
    CommandsPlugin._command_history(stub)
    assert PersistentDict(PID, file, "c")["history"] == []


def test_update_version_2_drops_old_keys(tmp_path: Path) -> None:
    file = tmp_path / "settingvalues.txt"
    old = PersistentDict(PID, file, "c")
    old.update({"lastcmd": "look", "cmdcount": 4, "spamcount": 20})
    old.sync()

    values = PersistentDict(PID, file, "c")
    settings_stub = SimpleNamespace(
        settings_values={PID: values}, settings_info={PID: {"spamcount": 1}}
    )
    stub = MagicMock()
    stub.plugin_id = PID
    stub.api = lambda _name: (
        lambda pid, key: SettingsPlugin._api_setting_stored_remove(
            settings_stub,
            pid,
            key,
        )
    )
    CommandsPlugin._update_version_2(stub)
    values.sync()
    assert dict(PersistentDict(PID, file, "c")) == {"spamcount": 20}
