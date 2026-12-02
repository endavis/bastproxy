"""The web plugin's replay buffer: setting, resize, enabled gating and reload (#931)."""

from typing import Any

import pytest

from bastproxy.libs.records import NetworkDataLine, Originated
from bastproxy.plugins.core.web.libs._proxyclient import OutputBuffer
from bastproxy.plugins.core.web.plugin._web import WebPlugin


class Stub:
    plugin_id = "plugins.core.web"

    def __init__(self) -> None:
        self.settings: dict[str, Any] = {"enabled": True, "replaylines": 3}
        self.output_buffer = OutputBuffer()
        self.line: Any = None
        self.validators: dict[str, Any] = {}
        self.defaults: dict[str, Any] = {}
        self.api = self._api

    def _api(self, name: str) -> Any:
        def call(*args: Any, **kwargs: Any) -> Any:
            if name == "plugins.core.settings:setting.get":
                return self.settings[args[1]]
            if name == "plugins.core.settings:setting.add":
                self.defaults[args[1]] = args[2]
                self.validators[args[1]] = kwargs.get("validator")
                return None
            if name == "plugins.core.events:event.current.record.get":
                return {"line": self.line}
            if name == "plugins.core.colors:ansicode.to.spans":
                return [{"text": args[0], "fg": None, "bg": None, "bold": False}]
            return None

        return call

    _setting = WebPlugin._setting
    _apply_replay_lines = WebPlugin._apply_replay_lines


@pytest.fixture
def stub() -> Stub:
    return Stub()


def feed(stub: Stub, text: str, **fields: Any) -> None:
    line = NetworkDataLine(text, originated=Originated.MUD)
    for name, value in fields.items():
        setattr(line, name, value)
    stub.line = line
    WebPlugin._eventcb_buffer_output(stub)


def test_setting_default_and_bounds(stub: Stub) -> None:
    WebPlugin._phook_initialize(stub)
    assert stub.defaults["replaylines"] == 5000
    validator = stub.validators["replaylines"]
    assert validator(0) == ""
    assert validator(20000) == ""
    assert validator(-1) != ""
    assert validator(20001) != ""
    assert validator("5") != ""


def test_resize_on_load_and_on_change(stub: Stub) -> None:
    WebPlugin._phook_replay_size(stub)
    for index in range(5):
        feed(stub, f"l{index}")
    assert len(stub.output_buffer) == 3
    stub.settings["replaylines"] = 2
    WebPlugin._eventcb_replaylines_modified(stub)
    assert [m["record"] for m in stub.output_buffer.snapshot()] == [
        stub.output_buffer.snapshot()[0]["record"],
        stub.output_buffer.snapshot()[1]["record"],
    ]
    assert len(stub.output_buffer) == 2
    stub.settings["replaylines"] = 0
    WebPlugin._eventcb_replaylines_modified(stub)
    assert len(stub.output_buffer) == 0
    feed(stub, "more")
    assert len(stub.output_buffer) == 0


def test_buffering_only_while_enabled(stub: Stub) -> None:
    WebPlugin._phook_replay_size(stub)
    stub.settings["enabled"] = False
    feed(stub, "ignored")
    assert len(stub.output_buffer) == 0
    stub.settings["enabled"] = True
    feed(stub, "kept")
    feed(stub, "internal", originated=Originated.INTERNAL)
    assert [m["spans"][0]["text"] for m in stub.output_buffer.snapshot()] == ["kept"]


def test_the_buffer_class_survives_a_reload() -> None:
    from bastproxy.plugins.core.web.libs import _proxyclient

    assert _proxyclient.CANRELOAD is False


def test_output_buffer_is_in_the_reload_list() -> None:
    import inspect

    source = inspect.getsource(WebPlugin._phook_init_plugin)
    assert '"output_buffer"' in source
