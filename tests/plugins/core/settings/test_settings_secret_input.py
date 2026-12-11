"""A secret setting registers its name so typed values are masked in logs (#591)."""

from bastproxy.libs.logger import redact_typed_setting
from bastproxy.plugins.core.settings.libs._settinginfo import SettingInfo


def test_a_secret_setting_registers_for_input_masking() -> None:
    SettingInfo("regtoken591", "", "a secret", str, secret=True)
    assert redact_typed_setting("#bp.x.y.set regtoken591 abc") == "#bp.x.y.set regtoken591 ********"


def test_a_plain_setting_does_not_register() -> None:
    SettingInfo("plain591", "", "plain", str)
    assert redact_typed_setting("#bp.x.y.set plain591 abc") == "#bp.x.y.set plain591 abc"
