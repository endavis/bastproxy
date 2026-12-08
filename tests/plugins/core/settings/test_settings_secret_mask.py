"""A secret setting is masked in terminal output and the changed-by-user event (#919)."""

from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

from bastproxy.plugins.core.settings.plugin import _settings
from bastproxy.plugins.core.settings.plugin._settings import (
    SETTING_CHANGED_BY_USER_EVENT,
    SettingsPlugin,
)

PID = "plugins.test.a"
MASK = "********"


def _stub(*, secret: bool, value: str = "hunter2") -> tuple[Any, MagicMock]:
    stub = MagicMock()
    stub.plugin_id = "plugins.core.settings"
    stub.settings_map = {"foo": [PID]}
    current = {"v": value}
    info = SimpleNamespace(
        hidden=False,
        readonly=False,
        stype="str",
        aftersetmessage="",
        nocolor=False,
        help="some help",
        secret=secret,
    )
    raise_event = MagicMock()

    def set_value(_pid: str, _name: str, new: Any) -> None:
        current["v"] = new

    def api(name: str) -> Any:
        if name == "plugins.core.settings:setting.info.get":
            return lambda _pid, _setting: info
        if name == "plugins.core.settings:setting.get":
            return lambda _pid, _setting: current["v"]
        if name == "plugins.core.settings:setting.set":
            return set_value
        if name == "plugins.core.events:event.raise":
            return raise_event
        return MagicMock()

    stub.api = api
    stub.format_setting_for_print = lambda *a: SettingsPlugin.format_setting_for_print(stub, *a)
    stub._raise_changed_by_user = lambda *a: SettingsPlugin._raise_changed_by_user(stub, *a)
    return stub, raise_event


def test_format_setting_for_print_masks_a_secret() -> None:
    stub, _ = _stub(secret=True)
    assert SettingsPlugin.format_setting_for_print(stub, PID, "foo") == MASK


def test_format_setting_for_print_shows_a_non_secret() -> None:
    stub, _ = _stub(secret=False)
    assert SettingsPlugin.format_setting_for_print(stub, PID, "foo") == "hunter2"


def test_setting_format_has_no_value_for_a_secret() -> None:
    stub, _ = _stub(secret=True)
    line = SettingsPlugin._api_setting_format(stub, PID, "foo")
    assert "hunter2" not in line
    assert MASK in line


def test_setting_format_shows_value_for_a_non_secret() -> None:
    stub, _ = _stub(secret=False)
    assert "hunter2" in SettingsPlugin._api_setting_format(stub, PID, "foo")


def test_changed_by_user_event_carries_the_mask_for_a_secret() -> None:
    stub, raise_event = _stub(secret=True)
    with patch.object(_settings, "get_output_client", return_value="c1"):
        ok, msg = SettingsPlugin._api_setting_set_from_user(stub, "foo", "newpass", PID)
    assert ok
    assert "newpass" not in str(msg)
    raise_event.assert_called_once_with(
        SETTING_CHANGED_BY_USER_EVENT,
        event_args={
            "plugin": PID,
            "setting": "foo",
            "old": MASK,
            "new": MASK,
            "client_uuid": "c1",
        },
    )


def test_changed_by_user_event_carries_values_for_a_non_secret() -> None:
    stub, raise_event = _stub(secret=False)
    with patch.object(_settings, "get_output_client", return_value="c1"):
        SettingsPlugin._api_setting_set_from_user(stub, "foo", "newpass", PID)
    args = raise_event.call_args.kwargs["event_args"]
    assert (args["old"], args["new"]) == ("hunter2", "newpass")
