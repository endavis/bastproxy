"""SettingInfo.secret: the flag defaults to False and is set by a keyword (#919)."""

from bastproxy.plugins.core.settings.libs._settinginfo import SettingInfo


def test_secret_defaults_to_false() -> None:
    assert SettingInfo("a", 1, "help", int).secret is False


def test_secret_is_set_from_the_keyword() -> None:
    assert SettingInfo("a", 1, "help", int, secret=True).secret is True


def test_secret_does_not_change_the_other_flags() -> None:
    info = SettingInfo("a", 1, "help", int, secret=True)
    assert (info.hidden, info.readonly, info.nocolor) == (False, False, False)
