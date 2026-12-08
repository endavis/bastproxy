"""Tests for setting choices (#1017)."""

from typing import Any
from unittest.mock import MagicMock

import pytest

from bastproxy.plugins.core.settings.libs._settinginfo import (
    SettingInfo,
    SettingValidationError,
    choices_error,
)
from bastproxy.plugins.core.settings.plugin._settings import SettingsPlugin
from bastproxy.plugins.core.utils.plugin._utils import CONVERTERS

PID = "plugins.test.a"
MESSAGE = "the value must be one of: fast, slow"


class _Values(dict[str, Any]):
    """PersistentDict stand-in."""

    def sync(self) -> None:
        """Do nothing."""


def _stub(stored: dict[str, Any] | None = None, utils: bool = True) -> MagicMock:
    stub = MagicMock()
    stub.plugin_id = "plugins.core.settings"
    stub.settings_map = {}
    stub.settings_info = {}
    stub.settings_values = {PID: _Values(stored or {})}
    stub._convert_and_validate = lambda *a: SettingsPlugin._convert_and_validate(stub, *a)

    def api(name: str) -> Any:
        if name == "libs.api:api.exists":
            return lambda _n: utils
        if name == "plugins.core.utils:value.verify":
            return lambda value, vtype: CONVERTERS[vtype](value)
        if name == "libs.plugins.loader:plugin.is.loaded":
            return lambda _n: utils
        if name == "plugins.core.settings:setting.get":
            return lambda pid, s: SettingsPlugin._api_setting_get(stub, pid, s)
        if name == "plugins.core.settings:setting.is.hidden":
            return lambda *_a: False
        return lambda *a, **k: False

    stub.api = api
    stub.api.startup = True
    return stub


def _add(stub: MagicMock, default: Any = "fast", stype: Any = str, **kwargs: Any) -> None:
    kwargs.setdefault("choices", ["fast", "slow"])
    SettingsPlugin._api_setting_add(stub, PID, "foo", default, stype, "help", **kwargs)


def test_choices_default_none_and_stored_as_list() -> None:
    assert SettingInfo("a", 1, "h", int).choices is None
    assert SettingInfo("a", "x", "h", str, choices=("x", "y")).choices == ["x", "y"]


def test_choices_error_message_does_not_repeat_the_value() -> None:
    info = SettingInfo("a", "fast", "h", str, choices=["fast", "slow"])
    assert choices_error(info, "fast") == ""
    assert choices_error(info, "sekrit") == MESSAGE


def test_set_in_choices_is_stored() -> None:
    stub = _stub()
    _add(stub)
    assert SettingsPlugin._api_setting_set(stub, PID, "foo", "slow") is True
    assert stub.settings_values[PID]["foo"] == "slow"


def test_set_outside_choices_raises_and_keeps_old_value() -> None:
    stub = _stub()
    _add(stub)
    with pytest.raises(SettingValidationError) as err:
        SettingsPlugin._api_setting_set(stub, PID, "foo", "medium")
    assert str(err.value) == MESSAGE
    assert stub.settings_values[PID]["foo"] == "fast"


def test_match_is_exact() -> None:
    stub = _stub()
    _add(stub)
    with pytest.raises(SettingValidationError):
        SettingsPlugin._api_setting_set(stub, PID, "foo", "FAST")


def test_int_choices_convert_then_match() -> None:
    stub = _stub()
    _add(stub, 1, int, choices=[1, 2, 3])
    assert SettingsPlugin._api_setting_set(stub, PID, "foo", "2") is True
    assert stub.settings_values[PID]["foo"] == 2
    with pytest.raises(SettingValidationError, match="1, 2, 3"):
        SettingsPlugin._api_setting_set(stub, PID, "foo", "9")


def test_fallback_branch_without_utils_gives_the_same_message() -> None:
    stub = _stub(utils=False)
    _add(stub)
    with pytest.raises(SettingValidationError) as err:
        SettingsPlugin._api_setting_set(stub, PID, "foo", "medium")
    assert str(err.value) == MESSAGE


def test_choices_are_checked_before_the_validator() -> None:
    calls: list[str] = []

    def validator(value: str) -> str:
        calls.append(value)
        return "validator says no"

    stub = _stub()
    _add(stub, validator=validator)
    calls.clear()
    with pytest.raises(SettingValidationError) as err:
        SettingsPlugin._api_setting_set(stub, PID, "foo", "medium")
    assert str(err.value) == MESSAGE
    assert calls == []


def test_stored_value_outside_choices_is_replaced_by_default() -> None:
    stub = _stub({"foo": "medium"})
    _add(stub)
    assert stub.settings_values[PID]["foo"] == "fast"


def test_default_outside_choices_is_logged(caplog: pytest.LogCaptureFixture) -> None:
    stub = _stub()
    with caplog.at_level("DEBUG"):
        _add(stub, "medium")
    assert "invalid" in caplog.text


def test_set_from_user_returns_the_message() -> None:
    stub = _stub()
    _add(stub)
    stub.settings_map = {"foo": [PID]}
    info = stub.settings_info[PID]["foo"]

    def api(name: str) -> Any:
        if name == "plugins.core.settings:setting.info.get":
            return lambda _pid, _s: info
        if name == "plugins.core.settings:setting.set":
            return lambda pid, s, v: SettingsPlugin._api_setting_set(stub, pid, s, v)
        return _stub().api(name)

    stub.api = api
    result = SettingsPlugin._api_setting_set_from_user(stub, "foo", "medium")
    assert result == (False, [MESSAGE])
