"""The ntfy topic is a secret setting, like the token, and a saved topic still works (#1148)."""

import json
import logging
from typing import Any
from unittest.mock import MagicMock

import pytest

from bastproxy.plugins.client.ntfy.plugin._ntfy import NtfyPlugin
from bastproxy.plugins.core.settings.libs._settinginfo import SettingInfo
from bastproxy.plugins.core.settings.plugin._settings import SettingsPlugin
from bastproxy.plugins.core.utils.plugin._utils import CONVERTERS
from bastproxy.plugins.web.plugins.libs._data import plugin_detail, snapshot
from tests.plugins.web.plugins._world import ALPHA, World

from .conftest import make_stub

NTFY_ID = "plugins.client.ntfy"
SAVED_TOPIC = "saved_topic_1148"
BAD_SAVED_TOPIC = "bad/saved_topic_1148"


def added_settings() -> dict[str, dict[str, Any]]:
    """Run the plugin's setting registration and return each setting's arguments."""
    stub = make_stub()
    added: dict[str, dict[str, Any]] = {}

    def api(name: str) -> Any:
        if name == "plugins.core.settings:setting.add":

            def add(
                plugin_id: str, setting: str, default: Any, stype: Any, help: str, **kw: Any
            ) -> None:
                added[setting] = {"default": default, "stype": stype, "help": help, **kw}

            return add
        return MagicMock()

    stub.api.side_effect = api
    NtfyPlugin._phook_initialize(stub)
    return added


def settings_stub(stored: dict[str, Any]) -> MagicMock:
    """A stand-in settings plugin holding the saved values of the ntfy plugin."""
    stub = MagicMock()
    stub.plugin_id = "plugins.core.settings"
    stub.settings_map = {}
    stub.settings_info = {}
    stub.settings_values = {NTFY_ID: dict(stored)}
    stub._convert_and_validate = lambda *a: SettingsPlugin._convert_and_validate(stub, *a)

    def api(name: str) -> Any:
        if name == "plugins.core.utils:value.verify":
            return lambda value, vtype: CONVERTERS[vtype](value)
        if name == "plugins.core.settings:setting.get":
            return lambda pid, s: SettingsPlugin._api_setting_get(stub, pid, s)
        return lambda *a, **k: True

    stub.api = api
    stub.api.startup = True
    return stub


def add_topic(stub: MagicMock) -> None:
    kwargs = dict(added_settings()["topic"])
    default, stype, help_text = kwargs.pop("default"), kwargs.pop("stype"), kwargs.pop("help")
    SettingsPlugin._api_setting_add(stub, NTFY_ID, "topic", default, stype, help_text, **kwargs)


def test_topic_and_token_are_both_secret() -> None:
    added = added_settings()
    assert added["topic"]["secret"] is True
    assert added["token"]["secret"] is True
    assert not added["server"].get("secret")
    assert not added["priority"].get("secret")


def test_web_settings_data_has_no_topic_value() -> None:
    kwargs = dict(added_settings()["topic"])
    info = SettingInfo(
        "topic", kwargs.pop("default"), kwargs.pop("help"), kwargs.pop("stype"), **kwargs
    )
    world = World()
    world.settings[ALPHA]["topic"] = info
    world.values[ALPHA]["topic"] = SAVED_TOPIC
    detail = plugin_detail(world.api, ALPHA)
    entry = next(s for s in detail["settings"] if s["name"] == "topic")
    assert entry["secret"] is True
    assert "value" not in entry
    assert "default" not in entry
    text = json.dumps(detail) + json.dumps(snapshot(world.api))
    assert SAVED_TOPIC not in text


def test_a_saved_topic_still_loads_and_is_used() -> None:
    settings = settings_stub({"topic": SAVED_TOPIC})
    add_topic(settings)
    assert settings.settings_info[NTFY_ID]["topic"].secret is True
    assert settings.settings_values[NTFY_ID]["topic"] == SAVED_TOPIC
    stub = make_stub(topic=settings.settings_values[NTFY_ID]["topic"], token="")
    NtfyPlugin._send(stub, "Title", "Body", None, [])
    assert stub.publish.call_args.args[1] == SAVED_TOPIC


def test_the_saved_topic_is_masked_when_printed() -> None:
    settings = settings_stub({"topic": SAVED_TOPIC})
    add_topic(settings)
    settings.api = lambda name: (
        (lambda pid, s: settings.settings_info[pid][s])
        if name == "plugins.core.settings:setting.info.get"
        else (lambda pid, s: settings.settings_values[pid][s])
    )
    shown = SettingsPlugin.format_setting_for_print(settings, NTFY_ID, "topic")
    assert SAVED_TOPIC not in shown
    assert shown == "********"


def test_an_invalid_saved_topic_is_not_written_to_the_log(
    caplog: pytest.LogCaptureFixture,
) -> None:
    settings = settings_stub({"topic": BAD_SAVED_TOPIC})
    with caplog.at_level(logging.DEBUG):
        add_topic(settings)
    assert settings.settings_values[NTFY_ID]["topic"] == ""
    assert "stored value" in caplog.text
    assert BAD_SAVED_TOPIC not in caplog.text
