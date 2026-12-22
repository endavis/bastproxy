"""The commands that take a secret declare it, so the data log masks the argument (#1115)."""

from bastproxy.plugins._baseplugin.libs._settings import Settings
from bastproxy.plugins.core.settings.plugin._settings import SettingsPlugin
from bastproxy.plugins.core.ssc.plugin._ssc import SSC

SECRET_OFFSET_API = "plugins.core.settings:setting.secret.offset.get"


def _declared(func: object) -> object:
    return func.command_data.command["kwargs"]["secret_args"]  # type: ignore[attr-defined]


def test_the_ssc_command_declares_all_of_its_arguments_secret() -> None:
    assert _declared(SSC._command_setssc) is True


def test_set_and_pset_declare_the_setting_offset_api() -> None:
    assert _declared(Settings._command_settings_plugin_set) == SECRET_OFFSET_API
    assert _declared(SettingsPlugin._command_settings_plugin_sets) == SECRET_OFFSET_API
