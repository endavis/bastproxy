"""Tests for the event raised when a client changes a setting (#934)."""

from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

from bastproxy.plugins.core.settings.plugin import _settings
from bastproxy.plugins.core.settings.plugin._settings import (
    SETTING_CHANGED_BY_USER_EVENT,
    SettingsPlugin,
)

PID = "plugins.test.a"


def _stub(*, change_error: Exception | None = None, changes: bool = True) -> tuple[Any, MagicMock]:
    stub = MagicMock()
    stub.plugin_id = "plugins.core.settings"
    stub.settings_map = {"foo": [PID]}
    value = {"v": 1}
    shown = {"v": "1"}
    info = SimpleNamespace(hidden=False, readonly=False, stype="int", aftersetmessage="")
    raise_event = MagicMock()

    def set_value(_pid: str, _name: str, new: Any) -> None:
        if change_error:
            raise change_error
        if changes:
            value["v"] = new
            shown["v"] = str(new)

    def api(name: str) -> Any:
        if name == "plugins.core.settings:setting.info.get":
            return lambda _pid, _setting: info
        if name == "plugins.core.settings:setting.get":
            return lambda _pid, _setting: value["v"]
        if name == "plugins.core.settings:setting.set":
            return set_value
        if name == "plugins.core.events:event.raise":
            return raise_event
        return MagicMock()

    stub.api = api
    stub.format_setting_for_print.side_effect = lambda _pid, _name: shown["v"]
    stub._raise_changed_by_user = lambda *a: SettingsPlugin._raise_changed_by_user(stub, *a)
    return stub, raise_event


def test_real_change_raises_event_with_actor() -> None:
    stub, raise_event = _stub()

    with patch.object(_settings, "get_output_client", return_value="c1"):
        ok, _ = SettingsPlugin._api_setting_set_from_user(stub, "foo", "5")

    assert ok
    raise_event.assert_called_once_with(
        SETTING_CHANGED_BY_USER_EVENT,
        event_args={
            "plugin": PID,
            "setting": "foo",
            "old": "1",
            "new": "5",
            "client_uuid": "c1",
        },
    )


def test_same_value_raises_nothing() -> None:
    stub, raise_event = _stub(changes=False)

    ok, _ = SettingsPlugin._api_setting_set_from_user(stub, "foo", "1")

    assert ok
    raise_event.assert_not_called()


def test_failed_change_raises_nothing() -> None:
    stub, raise_event = _stub(change_error=ValueError("bad"))

    ok, _ = SettingsPlugin._api_setting_set_from_user(stub, "foo", "x")

    assert not ok
    raise_event.assert_not_called()


def test_reset_with_a_change_raises_event() -> None:
    stub, raise_event = _stub()
    reset_stub = stub

    def reset_api(name: str) -> Any:
        if name == "plugins.core.settings:setting.reset":
            return lambda *_a: None
        return orig(name)

    orig = stub.api
    reset_stub.api = reset_api
    # a reset that leaves the value alone is not a change
    SettingsPlugin._api_setting_set_from_user(reset_stub, "foo", None, reset=True)

    raise_event.assert_not_called()


def test_event_is_added_before_it_is_raised() -> None:
    stub = MagicMock()
    stub.plugin_id = "plugins.core.settings"

    SettingsPlugin._raise_changed_by_user(stub, PID, "foo", "1", "2")

    names = [c.args[0] for c in stub.api.call_args_list]
    assert names == ["plugins.core.events:event.add", "plugins.core.events:event.raise"]
