"""Where the value starts in the arguments of set and pset (#1115)."""

import pytest

from bastproxy.plugins.core.settings.libs._secretargs import secret_value_offset
from bastproxy.plugins.core.settings.libs._settinginfo import SettingInfo
from bastproxy.plugins.core.settings.plugin._settings import SettingsPlugin

VALUE = "tk_VALUE_do_not_log"


def _always(_name: str) -> bool:
    return True


@pytest.mark.parametrize(
    "arg_string",
    [
        f"token {VALUE}",
        f"'token' {VALUE}",
        f'"token" {VALUE}',
        f"-p plugins.client.x token {VALUE}",
        f"token -p plugins.client.x {VALUE}",
        f"token {VALUE} -p plugins.client.x",
        f"--plugin=plugins.client.x token {VALUE}",
        f"--plugin plugins.client.x token {VALUE}",
        f"-pplugins.client.x token {VALUE}",
        f"-- token {VALUE}",
        f"token -- {VALUE}",
        f"  token   {VALUE}",
        f"token '{VALUE}",  # an unbalanced quote
        f"token -{VALUE}",  # a value that starts with a dash
    ],
)
def test_the_value_offset_is_found_in_each_form(arg_string: str) -> None:
    offset = secret_value_offset(arg_string, _always)
    assert offset is not None
    assert VALUE[:6] in arg_string[offset:]
    assert arg_string[:offset].strip().split()[-1] != VALUE


@pytest.mark.parametrize(
    "arg_string",
    ["", "list", "token", "'token'", "token --default", "-p plugins.client.x token", "token -p x"],
)
def test_no_value_means_no_offset(arg_string: str) -> None:
    assert secret_value_offset(arg_string, _always) is None


def test_the_offset_is_returned_only_for_a_secret_name() -> None:
    assert secret_value_offset("plain abc", lambda name: name == "token") is None
    assert secret_value_offset("token abc", lambda name: name == "token") == len("token ")


def test_the_name_is_passed_without_its_quotes() -> None:
    seen: list[str] = []

    def record(name: str) -> bool:
        seen.append(name)
        return True

    secret_value_offset("'my token' abc", record)
    assert seen == ["my token"]


def _plugin() -> SettingsPlugin:
    plugin = object.__new__(SettingsPlugin)
    plugin.settings_info = {
        "plugins.a": {
            "token": SettingInfo("token", "", "secret", str, secret=True),
            "plain": SettingInfo("plain", "", "plain", str),
            "shared": SettingInfo("shared", "", "plain here", str),
        },
        "plugins.b": {"shared": SettingInfo("shared", "", "secret there", str, secret=True)},
    }
    return plugin


def test_a_secret_setting_is_masked_and_an_ordinary_one_is_not() -> None:
    plugin = _plugin()
    assert plugin._api_setting_secret_offset_get(f"token {VALUE}") == len("token ")
    assert plugin._api_setting_secret_offset_get("plain abc") is None


def test_a_name_that_is_secret_in_any_plugin_is_masked() -> None:
    assert _plugin()._api_setting_secret_offset_get("shared abc") == len("shared ")


def test_a_name_no_plugin_has_is_masked() -> None:
    assert _plugin()._api_setting_secret_offset_get("nosuch abc") == len("nosuch ")


def test_set_alone_and_a_secret_name_with_no_value_are_unchanged() -> None:
    plugin = _plugin()
    assert plugin._api_setting_secret_offset_get("") is None
    assert plugin._api_setting_secret_offset_get("token") is None
