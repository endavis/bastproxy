"""A secret setting's value stays out of the changed event, records and logs (#1146).

These tests run the real settings and events plugins.
"""

# Standard Library
import logging
from collections.abc import Iterator
from pathlib import Path
from typing import Any

# 3rd Party
import pytest

# Project
from bastproxy.libs.api import API
from bastproxy.libs.plugins.plugininfo import PluginInfo
from bastproxy.libs.records.managers.records import RMANAGER
from bastproxy.plugins.core.events.plugin._events import EventsPlugin
from bastproxy.plugins.core.settings.plugin._settings import SECRET_MASK, SettingsPlugin

OWNER = "plugins.test.owner"
TYPED_TEXT = "s3cr3t-value-1146"
OTHER_VALUE = "plain-value-1146"
# the APIs the fixture registers itself
REPLACED = ("libs.plugins.loader:", "plugins.")


def _info(plugin_id: str, data_dir: Path) -> PluginInfo:
    info = PluginInfo(plugin_id)
    info.data_directory = data_dir / plugin_id
    return info


@pytest.fixture
def plugins(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[tuple[SettingsPlugin, EventsPlugin]]:
    """The real settings and events plugins, with a plugin that owns two settings."""
    # an API registry of its own: other tests in this process may have registered the real
    # loader or these plugins, and a second registration is refused
    monkeypatch.setattr(
        API,
        "_class_api",
        {name: item for name, item in API._class_api.items() if not name.startswith(REPLACED)},
    )
    settings = SettingsPlugin("plugins.core.settings", _info("plugins.core.settings", tmp_path))
    events = EventsPlugin("plugins.core.events", _info("plugins.core.events", tmp_path))
    (tmp_path / "owner").mkdir()
    api = API("test1146")
    api.add(
        "libs.plugins.loader",
        "plugin.is.loaded",
        lambda plugin_id: True,
        description="stand-in",
    )
    api.add(
        "libs.plugins.loader",
        "plugin.id.is.valid",
        lambda plugin_id: True,
        description="stand-in",
    )
    api.add(
        "libs.plugins.loader",
        "plugin.is.instantiated",
        lambda plugin_id: True,
        description="stand-in",
    )
    api.add("plugins.core.utils", "object.dump", str, description="stand-in")
    api.add(
        OWNER,
        "data.directory.get",
        lambda: tmp_path / "owner",
        description="stand-in",
    )
    settings.api("plugins.core.settings:setting.add")(
        "plugins.core.events", "log_savestate", False, bool, "stand-in"
    )
    monkeypatch.setattr(API, "startup", False)
    yield settings, events
    for toplevel in ("plugins.core.settings", "plugins.core.events"):
        api("libs.api:api.toplevel.remove")(toplevel)


def _add_settings(settings: SettingsPlugin) -> None:
    add = settings.api("plugins.core.settings:setting.add")
    add(OWNER, "token", "", str, "a secret", secret=True)
    add(OWNER, "plain", "", str, "not a secret")
    settings.api("plugins.core.settings:setting.initialize.for.plugin")(OWNER)


def _every_record_text() -> str:
    """The text of every update, extra and data of every record in the manager."""
    parts: list[str] = []
    for rtype, _count in RMANAGER.get_types():
        for record in RMANAGER.get_records(rtype, 100000) or []:
            parts.append(str(record))
            parts.append(record.one_line_summary())
            for update in record.updates:
                parts.append(str(update))
                parts.append(repr(update.extra))
            parts.extend(str(entry) for entry in getattr(record, "tracking_changes", list)())
    return "\n".join(parts)


class _Listener:
    """Registers on the owner's changed event and records what each raise carried."""

    def __init__(self, events: EventsPlugin, settings: SettingsPlugin, name: str) -> None:
        self.name = name
        self.calls: list[dict[str, Any]] = []
        self._events = events
        self._settings = settings
        events.api("plugins.core.events:event.add")(self.event_name, OWNER)
        events.events[self.event_name].register(self._callback, OWNER, prio=50)

    @property
    def event_name(self) -> str:
        return f"ev_{OWNER}_var_{self.name}_modified"

    def _callback(self) -> None:
        event = self._events.events[self.event_name]
        data = event.raised_events[next(reversed(event.raised_events))].event_data
        self.calls.append(
            {
                "newvalue": data["newvalue"],
                "oldvalue": data["oldvalue"],
                "real": self._settings.api("plugins.core.settings:setting.get")(OWNER, self.name),
            }
        )


def _set(settings: SettingsPlugin, name: str, value: str) -> None:
    settings.api("plugins.core.settings:setting.set")(OWNER, name, value)


def test_secret_value_is_masked_in_the_event_and_read_with_get(
    plugins: tuple[SettingsPlugin, EventsPlugin],
) -> None:
    settings, events = plugins
    _add_settings(settings)
    listener = _Listener(events, settings, "token")
    _set(settings, "token", TYPED_TEXT)
    _set(settings, "token", OTHER_VALUE)
    assert listener.calls == [
        {"newvalue": SECRET_MASK, "oldvalue": "", "real": TYPED_TEXT},
        {"newvalue": SECRET_MASK, "oldvalue": SECRET_MASK, "real": OTHER_VALUE},
    ]


def test_secret_set_leaves_no_value_in_records_or_log(
    plugins: tuple[SettingsPlugin, EventsPlugin], caplog: pytest.LogCaptureFixture
) -> None:
    settings, events = plugins
    _add_settings(settings)
    _Listener(events, settings, "token")
    caplog.set_level(logging.DEBUG)
    _set(settings, "token", TYPED_TEXT)
    _set(settings, "token", OTHER_VALUE)
    settings.api("plugins.core.settings:setting.reset")(OWNER, "token")
    records = _every_record_text()
    assert "ProcessRaisedEvent" in records
    assert caplog.records
    for value in (TYPED_TEXT, OTHER_VALUE):
        assert value not in records
        assert value not in caplog.text


def test_secret_set_to_empty_keeps_the_empty_value(
    plugins: tuple[SettingsPlugin, EventsPlugin],
) -> None:
    settings, events = plugins
    _add_settings(settings)
    listener = _Listener(events, settings, "token")
    _set(settings, "token", TYPED_TEXT)
    _set(settings, "token", "")
    assert listener.calls[1] == {"newvalue": "", "oldvalue": SECRET_MASK, "real": ""}


def test_non_secret_setting_event_is_unchanged(
    plugins: tuple[SettingsPlugin, EventsPlugin],
) -> None:
    settings, events = plugins
    _add_settings(settings)
    listener = _Listener(events, settings, "plain")
    _set(settings, "plain", OTHER_VALUE)
    assert listener.calls == [{"newvalue": OTHER_VALUE, "oldvalue": "", "real": OTHER_VALUE}]


def test_raise_all_masks_a_secret_and_keeps_the_init_marker(
    plugins: tuple[SettingsPlugin, EventsPlugin], caplog: pytest.LogCaptureFixture
) -> None:
    settings, events = plugins
    _add_settings(settings)
    secret = _Listener(events, settings, "token")
    plain = _Listener(events, settings, "plain")
    settings.settings_values[OWNER]["token"] = TYPED_TEXT
    settings.settings_values[OWNER]["plain"] = OTHER_VALUE
    caplog.set_level(logging.DEBUG)
    settings.api("plugins.core.settings:setting.event.raise.all")(OWNER)
    assert secret.calls == [{"newvalue": SECRET_MASK, "oldvalue": "__init__", "real": TYPED_TEXT}]
    assert plain.calls == [{"newvalue": OTHER_VALUE, "oldvalue": "__init__", "real": OTHER_VALUE}]
    assert TYPED_TEXT not in _every_record_text()
    assert TYPED_TEXT not in caplog.text


def test_raise_all_keeps_an_empty_secret_empty(
    plugins: tuple[SettingsPlugin, EventsPlugin],
) -> None:
    settings, events = plugins
    _add_settings(settings)
    listener = _Listener(events, settings, "token")
    settings.api("plugins.core.settings:setting.event.raise.all")(OWNER)
    assert listener.calls == [{"newvalue": "", "oldvalue": "__init__", "real": ""}]
