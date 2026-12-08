"""The plugin data: the list, one plugin's detail and the topic snapshot (#919)."""

import argparse
import json

from bastproxy.plugins.core.settings.libs._settinginfo import SettingInfo
from bastproxy.plugins.web.plugins.libs._data import (
    argument_entries,
    command_entries,
    plugin_detail,
    plugin_list,
    snapshot,
)

from ._world import ALPHA, BETA, CORE, World


def test_the_list_marks_required_and_non_reloadable_plugins() -> None:
    entries = {e["id"]: e for e in plugin_list(World().api)}
    assert list(entries) == [ALPHA, BETA, CORE]
    assert entries[ALPHA] == {
        "id": ALPHA,
        "name": "Alpha",
        "short_name": "alpha",
        "package": "demo",
        "version": 2,
        "purpose": "does alpha",
        "can_reload": True,
        "can_unload": True,
    }
    assert (entries[BETA]["can_reload"], entries[BETA]["can_unload"]) == (False, False)
    assert (entries[CORE]["can_reload"], entries[CORE]["can_unload"]) == (True, False)


def test_the_detail_has_help_settings_and_commands() -> None:
    detail = plugin_detail(World().api, ALPHA)
    assert detail["plugin"]["id"] == ALPHA
    assert detail["help"].startswith("A stand-in for the plugin")
    names = [s["name"] for s in detail["settings"]]
    assert names == ["count", "fixed", "label", "token"]
    count = detail["settings"][0]
    assert count == {
        "name": "count",
        "type": "int",
        "help": "a count",
        "readonly": False,
        "secret": False,
        "choices": None,
        "value": 5,
        "default": 5,
    }
    assert detail["settings"][1]["readonly"] is True
    json.dumps(detail)


def test_a_detail_without_a_module_has_empty_help() -> None:
    assert plugin_detail(World().api, BETA)["help"] == ""


def test_command_arguments_are_described_and_the_default_command_is_left_out() -> None:
    commands = command_entries(World().api, ALPHA)
    assert [c["name"] for c in commands] == ["go"]
    go = commands[0]
    assert go["command"] == "#bp.demo.alpha.go"
    assert go["group"] == "Demo"
    assert go["short_help"] == "short"
    assert go["description"] == "move somewhere\nmore text"
    arguments = {a["name"]: a for a in go["arguments"]}
    assert list(arguments) == ["target", "speed", "mode", "verbose"]
    assert arguments["target"] == {
        "name": "target",
        "flags": [],
        "help": "where to go",
        "required": False,
        "default": "home",
        "nargs": "?",
        "choices": None,
    }
    assert arguments["speed"]["help"] == "how fast, default 3"
    assert arguments["speed"]["flags"] == ["-s", "--speed"]
    assert arguments["mode"]["required"] is True
    assert arguments["mode"]["choices"] == ["a", "b"]
    assert arguments["verbose"]["default"] is False


def test_a_store_true_help_switch_is_not_an_argument() -> None:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("-h", "--help", help="show help", action="store_true")
    parser.add_argument("target", nargs="?", help="where to go")
    assert [a["name"] for a in argument_entries(parser)] == ["target"]


def test_a_plugin_without_commands_has_none() -> None:
    assert command_entries(World().api, BETA) == []


def test_hidden_settings_are_absent_and_secret_ones_have_no_value() -> None:
    world = World()
    detail = plugin_detail(world.api, ALPHA)
    assert "inner" not in [s["name"] for s in detail["settings"]]
    token = next(s for s in detail["settings"] if s["name"] == "token")
    assert token == {
        "name": "token",
        "type": "str",
        "help": "a token",
        "readonly": False,
        "secret": True,
        "choices": None,
    }
    text = json.dumps(detail) + json.dumps(snapshot(world.api))
    assert "sekrit" not in text


def test_the_snapshot_has_plugins_and_visible_non_secret_values() -> None:
    data = snapshot(World().api)
    assert [p["id"] for p in data["plugins"]] == [ALPHA, BETA, CORE]
    assert data["settings"] == {ALPHA: {"count": 5, "fixed": "f", "label": "x"}}


def test_a_setting_with_choices_sends_them_and_others_send_none() -> None:
    world = World()
    world.settings[ALPHA]["mode"] = SettingInfo(
        "mode", "fast", "the mode", str, choices=["fast", "slow"]
    )
    world.values[ALPHA]["mode"] = "fast"
    detail = plugin_detail(world.api, ALPHA)
    by_name = {s["name"]: s for s in detail["settings"]}
    assert by_name["mode"]["choices"] == ["fast", "slow"]
    assert by_name["count"]["choices"] is None
    assert by_name["token"]["choices"] is None
    json.dumps(detail)
