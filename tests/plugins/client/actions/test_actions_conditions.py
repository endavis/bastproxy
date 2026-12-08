# Project: bastproxy
# Filename: tests/plugins/client/actions/test_actions_conditions.py
#
# File Description: Tests for the condition actions of the actions plugin
#
# By: Bast
"""Unit tests for GMCP condition actions in `plugins.client.actions` (issue #1007)."""

import logging
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from bastproxy.libs.persistentdict import PersistentDict
from bastproxy.plugins.client.actions.plugin import _actions as actions_module
from bastproxy.plugins.client.actions.plugin._actions import (
    COND_REF_RE,
    ActionsPlugin,
    expand_command,
)
from bastproxy.plugins.client.actions.plugin._watch import ConditionWatch

from .test_actions import PID, FakeApi

ROOM = "ev_libs.net.mud_gmcp_room"
CHAR = "ev_libs.net.mud_gmcp_char"
HP_LOW = "char.vitals.hp<25% of char.maxstats.maxhp"


def _plugin(tmp_path: Path, args: dict[str, Any] | None = None) -> Any:
    plugin: Any = object.__new__(ActionsPlugin)
    plugin.plugin_id = PID
    plugin.actions = PersistentDict("x", tmp_path / "actions.txt", "c")
    plugin.groups = PersistentDict("x", tmp_path / "groups.txt", "c")
    plugin.state = PersistentDict("x", tmp_path / "state.txt", "c")
    plugin.session_hits = {}
    plugin.watch = ConditionWatch()
    plugin.cache = {}
    plugin.registered = []
    plugin.unregistered = []
    plugin.record = None
    plugin.mocks = {
        key: MagicMock()
        for key in (
            "trigger.add",
            "trigger.remove",
            "trigger.get",
            "trigger.register",
            "trigger.toggle.enable",
            "command.line.run",
        )
    }
    plugin.mocks["trigger.add"].return_value = SimpleNamespace(success=True, trigger=object())
    plugin.mocks["trigger.get"].return_value = None
    table: dict[str, Callable[..., Any]] = {
        "plugins.core.commands:command.prefix.get": lambda: "#bp",
        "libs.api:api.exists": lambda location: False,
        "plugins.core.commands:command.current.args.get": lambda: args,
        "plugins.core.colors:colorcode.escape": lambda s: s.replace("@", "@@"),
        "plugins.core.events:event.current.record.get": lambda: plugin.record,
        "plugins.core.events:event.register": lambda ev, func: plugin.registered.append(ev),
        "plugins.core.events:event.unregister": lambda ev, func: plugin.unregistered.append(ev),
        "libs.net.protocols:gmcp.cache.get": lambda package=None: plugin.cache.get(package),
        "plugins.core.commands:command.line.run": plugin.mocks["command.line.run"],
        f"{PID}:action.add": plugin._api_action_add,
        f"{PID}:action.remove": plugin._api_action_remove,
        f"{PID}:action.enabled.set": plugin._api_action_enabled_set,
        f"{PID}:action.group.enabled.set": plugin._api_action_group_enabled_set,
    }
    for key in ("add", "remove", "get", "register", "toggle.enable"):
        table[f"plugins.core.triggers:trigger.{key}"] = plugin.mocks[f"trigger.{key}"]
    plugin.api = FakeApi(table)
    return plugin


def _gmcp(p: Any, package: str, data: Any) -> None:
    """Store a GMCP package in the cache and raise its event, as the protocols code does."""
    p.cache[package] = data
    p.record = {"package": package, "data": data}
    p._eventcb_gmcp_changed()


def _ran(p: Any) -> list[str]:
    return [c.args[0] for c in p.mocks["command.line.run"].call_args_list]


def test_add_stores_condition_action(tmp_path: Path) -> None:
    """A condition action is stored with when and no regex, and its events are registered once."""
    p = _plugin(tmp_path)
    assert p._api_action_add("lowhp", "", "quaff", when=[HP_LOW, "room.info.num=5"]) is True
    assert p.actions["lowhp"] == {
        "when": [HP_LOW, "room.info.num=5"],
        "command": "quaff",
        "group": "",
        "enabled": True,
        "send": "execute",
        "id": 1,
        "hits": 0,
    }
    assert sorted(p.registered) == [CHAR, ROOM]
    p.mocks["trigger.add"].assert_not_called()


def test_add_does_not_fire_when_already_true(tmp_path: Path) -> None:
    """A condition already true at add fires only after it has been false."""
    p = _plugin(tmp_path)
    p.cache["room.info"] = {"num": 5}
    p.cache["room"] = None
    assert p._api_action_add("home", "", "say home", when=["room.info.num=5"])
    _gmcp(p, "room.info", {"num": 5})
    assert _ran(p) == []
    _gmcp(p, "room.info", {"num": 6})
    _gmcp(p, "room.info", {"num": 5})
    assert _ran(p) == ["say home"]


@pytest.mark.parametrize(
    "kwargs",
    [
        {"regex_text": "x", "when": ["a.b=1"]},
        {"regex_text": "", "when": ["a.b=1"], "matchcolor": True},
        {"regex_text": "", "when": ["a.b"]},
        {"regex_text": "", "when": ["a:b=1"]},
        {"regex_text": "", "when": ["a.b=1"], "command": "say %1"},
        {"regex_text": "", "when": ["a.b=1"], "command": "say %*"},
        {"regex_text": "", "when": ["a.b=1"], "command": "say %c"},
        {"regex_text": "", "when": ["a.b=1"], "command": "say %<x.y>"},
        {"regex_text": "", "when": ["a.b=1"], "command": ""},
    ],
)
def test_add_refuses_bad_input(tmp_path: Path, kwargs: dict[str, Any]) -> None:
    """A parse or reference error returns False and stores nothing."""
    p = _plugin(tmp_path)
    kwargs.setdefault("command", "go")
    with patch.object(actions_module, "log_to"):
        assert p._api_action_add("a", **kwargs) is False
    assert "a" not in p.actions
    assert p.registered == []


def test_literal_reference_is_accepted(tmp_path: Path) -> None:
    """%% makes a reference literal, so it needs no condition path."""
    p = _plugin(tmp_path)
    assert p._api_action_add("a", "", "say %%1 %%<q.r>", when=["a.b=1"]) is True


def test_edge_firing_and_counts(tmp_path: Path) -> None:
    """false to true fires once, true to true does not, true to false to true fires again."""
    p = _plugin(tmp_path)
    p._api_action_add("a", "", "go", when=["room.info.num=5"])
    _gmcp(p, "room.info", {"num": 4})
    assert _ran(p) == []
    _gmcp(p, "room.info", {"num": 5})
    _gmcp(p, "room.info", {"num": 5})
    assert _ran(p) == ["go"]
    _gmcp(p, "room.info", {"num": 4})
    _gmcp(p, "room.info", {"num": 5})
    assert _ran(p) == ["go", "go"]
    assert p.session_hits == {"a": 2}
    assert p.actions["a"]["hits"] == 2


def test_all_conditions_must_hold(tmp_path: Path) -> None:
    """Several conditions are ANDed and a later change to one of them fires on the edge."""
    p = _plugin(tmp_path)
    p._api_action_add("a", "", "go", when=["room.info.num=5", "char.vitals.hp<10"])
    _gmcp(p, "room.info", {"num": 5})
    _gmcp(p, "char.vitals", {"hp": 50})
    assert _ran(p) == []
    _gmcp(p, "char.vitals", {"hp": 5})
    assert _ran(p) == ["go"]


def test_two_conditions_on_one_path(tmp_path: Path) -> None:
    """A range uses two conditions on the same path."""
    p = _plugin(tmp_path)
    p._api_action_add("a", "", "go", when=["char.vitals.hp>10", "char.vitals.hp<50"])
    _gmcp(p, "char.vitals", {"hp": 60})
    _gmcp(p, "char.vitals", {"hp": 30})
    assert _ran(p) == ["go"]


def test_percentage_action(tmp_path: Path) -> None:
    """The percentage form reads the value and the base from different packages."""
    p = _plugin(tmp_path)
    p._api_action_add("lowhp", "", "quaff heal", when=[HP_LOW])
    _gmcp(p, "char.maxstats", {"maxhp": 100})
    _gmcp(p, "char.vitals", {"hp": 80})
    _gmcp(p, "char.vitals", {"hp": 20})
    assert _ran(p) == ["quaff heal"]


@pytest.mark.parametrize("send", ["client", "mud"])
def test_send_targets(tmp_path: Path, send: str) -> None:
    """client and mud actions send one text to that target."""
    p = _plugin(tmp_path)
    p._api_action_add("a", "", "hp %<char.vitals.hp>", send=send, when=["char.vitals.hp<10"])
    client = patch.object(actions_module, "SendDataDirectlyToClient")
    mud = patch.object(actions_module, "SendDataDirectlyToMud")
    with client as to_client, mud as to_mud:
        _gmcp(p, "char.vitals", {"hp": 5})
    sent, other = (to_client, to_mud) if send == "client" else (to_mud, to_client)
    sent.assert_called_once()
    assert [str(line.line) for line in sent.call_args.args[0]] == ["hp 5"]
    other.assert_not_called()
    p.mocks["command.line.run"].assert_not_called()
    assert p.session_hits == {"a": 1}


def test_disabled_does_not_run_but_tracks_state(tmp_path: Path) -> None:
    """A disabled action or group runs nothing; enabling while true does not fire."""
    p = _plugin(tmp_path)
    p._api_action_add("a", "", "go", group="g", when=["room.info.num=5"])
    p._api_action_enabled_set("a", False)
    _gmcp(p, "room.info", {"num": 5})
    assert _ran(p) == []
    p._api_action_enabled_set("a", True)
    _gmcp(p, "room.info", {"num": 5})
    assert _ran(p) == []
    p._api_action_group_enabled_set("g", False)
    _gmcp(p, "room.info", {"num": 4})
    _gmcp(p, "room.info", {"num": 5})
    assert _ran(p) == []
    p.mocks["trigger.toggle.enable"].assert_not_called()


def test_disconnect_resets_state(tmp_path: Path) -> None:
    """After a disconnect the same true value is a new edge."""
    p = _plugin(tmp_path)
    p._api_action_add("a", "", "go", when=["room.info.num=5"])
    _gmcp(p, "room.info", {"num": 5})
    p.cache.clear()
    p._eventcb_mud_disconnected()
    _gmcp(p, "room.info", {"num": 5})
    assert _ran(p) == ["go", "go"]


def test_replace_and_remove_manage_events_and_triggers(tmp_path: Path) -> None:
    """Replacing between kinds and removing unregister unused events and skip trigger calls."""
    p = _plugin(tmp_path)
    p._api_action_add("a", "", "go", when=["room.info.num=5"])
    p._api_action_add("b", "", "go", when=["room.info.num=6"])
    assert p.registered == [ROOM]
    p._api_action_add("a", "x", "go")
    assert p.unregistered == []
    assert "when" not in p.actions["a"]
    assert p.actions["a"]["id"] == 1
    p.mocks["trigger.add"].assert_called_once()
    p._api_action_add("a", "", "go", when=["char.vitals.hp<5"])
    p.mocks["trigger.remove"].assert_called_once_with("a", force=True)
    assert p.registered == [ROOM, CHAR]
    p.mocks["trigger.remove"].reset_mock()
    assert p._api_action_remove("a") is True
    assert p.unregistered == [CHAR]
    assert p._api_action_remove("b") is True
    assert p.unregistered == [CHAR, ROOM]
    p.mocks["trigger.remove"].assert_not_called()
    p._api_action_add("r", "x", "go")
    p._api_action_remove("r")
    p.mocks["trigger.remove"].assert_called_once()


def test_get_and_list_copy_when(tmp_path: Path) -> None:
    """Callers cannot change the stored when list."""
    p = _plugin(tmp_path)
    p._api_action_add("a", "", "go", when=["a.b=1"])
    got = p._api_action_get("a")
    got["when"].append("x")
    p._api_action_list()["a"]["when"].append("y")
    assert p.actions["a"]["when"] == ["a.b=1"]


def test_value_references(tmp_path: Path) -> None:
    """%<path> inserts the value; a dict is JSON and a bool is true; %% keeps it literal."""
    p = _plugin(tmp_path)
    command = "say %<char.vitals.hp> %<char.vitals> %<char.flag> %%<x.y>"
    when = ["char.vitals.hp<10", "char.vitals!=x", "char.flag=true"]
    assert p._api_action_add("a", "", command, when=when)
    p.cache["char.flag"] = True
    _gmcp(p, "char.vitals", {"hp": 5})
    assert _ran(p) == ['say 5 {"hp":5} true %<x.y>']


def test_value_reference_missing_is_empty(tmp_path: Path) -> None:
    """A reference to a value that was not read is empty."""
    parts = expand_command(
        "say [%<a.b>]",
        (),
        {},
        "",
        split_regex=None,
        separator="|",
        prefix="#bp",
        ref_re=COND_REF_RE,
    )
    assert parts == ["say []"]


@pytest.mark.parametrize(
    ("value", "command", "expected"),
    [
        ("a|b", "say %<a.b>", ["say a||b"]),
        ("@rX", "say %<a.b>", ["say @@rX"]),
        ("%{x}", "say %<a.b>", ["say %%{x}"]),
        ("a\r\nb", "say %<a.b>", ["say ab"]),
        ("x", "#bp.cmd.run %<a.b>", ["#bp.cmd.run x"]),
        ("a b", "#bp.cmd.run %<a.b>", ["#bp.cmd.run 'a b'"]),
        ("-v", "#bp.cmd.run %<a.b>", None),
        ("#bp.x", "%<a.b>", None),
    ],
)
def test_value_escaping_matches_matched_text(
    value: str, command: str, expected: list[str] | None
) -> None:
    """GMCP values are escaped and refused exactly as matched text is."""
    parts = expand_command(
        command,
        (),
        {"a.b": value},
        "",
        split_regex=r"(?<=[^\|])\|(?=[^\|])",
        separator="|",
        prefix="#bp",
        escape_command_references=True,
        ref_re=COND_REF_RE,
    )
    assert parts == expected


def test_injection_logs_warning_and_runs_nothing(tmp_path: Path) -> None:
    """A value that would start a proxy command logs a WARNING and nothing runs."""
    p = _plugin(tmp_path)
    p._api_action_add("a", "", "%<char.name>", when=["char.vitals.hp<10", "char.name!=x"])
    p.cache["char.name"] = "#bp.evil"
    with patch.object(actions_module, "log_to") as log:
        _gmcp(p, "char.vitals", {"hp": 5})
    assert _ran(p) == []
    assert log.call_args.args[1] == logging.WARNING
    assert p.session_hits == {}


def test_render_values(tmp_path: Path) -> None:
    """Scalars, bools, containers and missing values render as described."""
    render = actions_module._render_value
    assert render(5) == "5"
    assert render(True) == "true"
    assert render(None) == ""
    assert render({"a": [1, 2]}) == '{"a":[1,2]}'
    assert render(["x"]) == '["x"]'


def _args(**kwargs: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "name": "n",
        "regex": "say",
        "command": ["hi", "there"],
        "group": "",
        "disabled": False,
        "color": False,
        "when": None,
    }
    base.update(kwargs)
    return base


def test_command_add_when(tmp_path: Path) -> None:
    """--when twice: the regex word starts the command."""
    p = _plugin(tmp_path, _args(when=["room.info.num=5", "char.vitals.hp<10"]))
    assert p._command_add().success is True
    assert p.actions["n"]["when"] == ["room.info.num=5", "char.vitals.hp<10"]
    assert p.actions["n"]["command"] == "say hi there"
    assert "regex" not in p.actions["n"]


def test_command_add_when_quoted_command(tmp_path: Path) -> None:
    """A quoted command is the regex word, with no further words."""
    p = _plugin(tmp_path, _args(when=["a.b=1"], regex="say hi", command=[]))
    assert p._command_add().success is True
    assert p.actions["n"]["command"] == "say hi"


def test_command_add_when_color_refused(tmp_path: Path) -> None:
    """-c cannot go with --when."""
    p = _plugin(tmp_path, _args(when=["a.b=1"], color=True))
    assert p._command_add().success is False
    assert p.actions == {}


def test_command_add_when_empty_mud_line(tmp_path: Path) -> None:
    """-s mud with an empty command sends an empty line."""
    p = _plugin(tmp_path, _args(when=["a.b=1"], regex="", command=[], send="mud"))
    assert p._command_add().success is True
    assert p.actions["n"]["command"] == ""


def test_command_add_when_undoubles_separator(tmp_path: Path) -> None:
    """A doubled separator in --when and the command is stored single."""
    p = _plugin(tmp_path, _args(when=["a.b=x||y"], regex="say", command=["a||b"]))
    assert p._command_add().success is True
    assert p.actions["n"]["when"] == ["a.b=x|y"]
    assert p.actions["n"]["command"] == "say a|b"


def test_command_add_when_overwrite_and_errors(tmp_path: Path) -> None:
    """-o is required to replace and a bad condition reports a message."""
    p = _plugin(tmp_path, _args(when=["a.b=1"]))
    assert p._command_add().success is True
    assert p._command_add().success is False
    bad = _plugin(tmp_path, _args(name="m", when=["a.b"]))
    with patch.object(actions_module, "log_to"):
        result = bad._command_add()
    assert result.success is False
    assert "--when" in result.message[0]


def test_list_and_show(tmp_path: Path) -> None:
    """list and show describe a condition action, escaped; regex actions are unchanged."""
    p = _plugin(tmp_path, {"match": "", "name": "lowhp"})
    p._api_action_add("lowhp", "", "quaff @x", when=[HP_LOW, "room.info.num=5"])
    p._api_action_add("rx", "^a$", "b")
    lines = p._command_list().message
    assert lines[0] == (f"[1] lowhp : when {HP_LOW} and room.info.num=5 -> quaff @@x")
    assert lines[1] == "[2] rx : ^a$ -> b"
    p.mocks["trigger.get"].reset_mock()
    shown = p._command_show().message
    assert f"when          : {HP_LOW}" in shown
    assert "when          : room.info.num=5" in shown
    assert "state         : false" in shown
    assert "command       : quaff @@x" in shown
    assert not any(line.startswith(("regex", "match color", "trigger hits")) for line in shown)
    p.mocks["trigger.get"].assert_not_called()


def test_persistence_and_after_load(tmp_path: Path) -> None:
    """A saved condition action is re-registered and seeded; a bad one is logged and kept."""
    p = _plugin(tmp_path)
    p._api_action_add("a", "", "go", when=["room.info.num=5"])
    p.actions["bad"] = {
        "when": ["nonsense"],
        "command": "y",
        "group": "",
        "enabled": True,
        "send": "execute",
        "id": 2,
        "hits": 0,
    }
    p.actions["old"] = {"regex": "x", "command": "y", "group": "", "enabled": True}
    p.actions.sync()
    q = _plugin(tmp_path)
    q.cache["room.info"] = {"num": 5}
    q._upgrade()
    assert q.actions["old"]["hits"] == 0
    assert q.actions["old"]["send"] == "execute"
    assert isinstance(q.actions["old"]["id"], int)
    with patch.object(actions_module, "log_to") as log:
        q._phook_actions_after_load()
    assert log.call_count == 2
    assert all("bad" in call.args for call in log.call_args_list)
    assert "bad" in q.actions
    assert q.registered == [ROOM]
    assert q.watch.state("a") is True
    _gmcp(q, "room.info", {"num": 5})
    assert _ran(q) == []
    _gmcp(q, "room.info", {"num": 4})
    _gmcp(q, "room.info", {"num": 5})
    assert _ran(q) == ["go"]


def test_questdone_fires_once_on_the_edge(tmp_path: Path) -> None:
    """Entering the questor room after a kill fires once, and quest completion re-arms nothing."""
    p = _plugin(tmp_path)
    p._api_action_add(
        "questdone",
        "",
        "quest complete",
        when=["room.info.details~questor", "comm.quest.action=killed"],
        send="mud",
    )
    with patch.object(actions_module, "SendDataDirectlyToMud") as to_mud:
        _gmcp(p, "comm.quest", {"action": "killed"})
        _gmcp(p, "room.info", {"details": "safe"})
        assert to_mud.call_count == 0
        _gmcp(p, "room.info", {"details": "bank,safe,trainer,questor"})
        assert to_mud.call_count == 1
        assert [str(line.line) for line in to_mud.call_args.args[0]] == ["quest complete"]
        _gmcp(p, "room.info", {"details": "safe, questor"})
        assert to_mud.call_count == 1
        _gmcp(p, "comm.quest", {"action": "comp"})
        _gmcp(p, "room.info", {"details": "safe"})
        _gmcp(p, "room.info", {"details": "questor"})
        assert to_mud.call_count == 1


def test_add_command_help_formats() -> None:
    """The help of ``add`` formats: a bare ``%`` in a help string crashes argparse."""
    import argparse

    data = ActionsPlugin._command_add.command_data
    parser = argparse.ArgumentParser(**data.argparse["kwargs"])
    for arg in data.arguments:
        parser.add_argument(*arg["args"], **arg["kwargs"])
    assert "25% of maxhp" in parser.format_help()


CLIENT = "ev_libs.state_changed_client"
ROOM_STATE = "state:client.mapper.room.current"


def _with_state(p: Any) -> dict[str, Any]:
    """Give the plugin a published-value store; returns the dict that backs it."""
    store: dict[str, Any] = {}
    p.api.table["libs.state:state.value.get"] = lambda name, default=None: store.get(name, default)
    return store


def _publish(p: Any, store: dict[str, Any], name: str, value: Any) -> None:
    """Change a published value and run the callback, as the state event does."""
    if value is None:
        store.pop(name, None)
    else:
        store[name] = value
    p.record = {"name": name, "old": None, "new": value, "owner": "x"}
    p._eventcb_state_changed()


def test_state_condition_subscribes_once_to_the_state_event(tmp_path: Path) -> None:
    p = _plugin(tmp_path)
    _with_state(p)
    assert p._api_action_add("a", "", "go", when=[f"{ROOM_STATE}=5"])
    assert p._api_action_add("b", "", "go", when=[f"{ROOM_STATE}=6"])
    assert p.registered == [CLIENT]
    p._api_action_remove("a")
    assert p.unregistered == []
    p._api_action_remove("b")
    assert p.unregistered == [CLIENT]


def test_state_condition_fires_on_the_edge_only(tmp_path: Path) -> None:
    p = _plugin(tmp_path)
    store = _with_state(p)
    p._api_action_add("home", "", "say home", when=[f"{ROOM_STATE}=5"])
    _publish(p, store, "client.mapper.room.current", "4")
    assert _ran(p) == []
    _publish(p, store, "client.mapper.room.current", "5")
    assert _ran(p) == ["say home"]
    _publish(p, store, "client.mapper.room.current", "5")
    assert _ran(p) == ["say home"]
    _publish(p, store, "client.mapper.room.current", "6")
    _publish(p, store, "client.mapper.room.current", "5")
    assert _ran(p) == ["say home", "say home"]


def test_state_condition_seeded_true_does_not_fire(tmp_path: Path) -> None:
    p = _plugin(tmp_path)
    store = _with_state(p)
    store["client.mapper.room.current"] = "5"
    p._api_action_add("home", "", "say home", when=[f"{ROOM_STATE}=5"])
    _publish(p, store, "client.mapper.room.current", "5")
    assert _ran(p) == []


def test_missing_state_value_is_false_and_remove_then_set_is_an_edge(tmp_path: Path) -> None:
    p = _plugin(tmp_path)
    store = _with_state(p)
    store["client.mapper.room.current"] = "5"
    p._api_action_add("home", "", "say home", when=[f"{ROOM_STATE}=5"])
    _publish(p, store, "client.mapper.room.current", None)
    assert _ran(p) == []
    _publish(p, store, "client.mapper.room.current", "5")
    assert _ran(p) == ["say home"]


def test_state_list_membership(tmp_path: Path) -> None:
    p = _plugin(tmp_path)
    store = _with_state(p)
    p._api_action_add("tag", "", "say hit", when=["state:client.mapper.tags~shop"])
    _publish(p, store, "client.mapper.tags", ["inn"])
    assert _ran(p) == []
    _publish(p, store, "client.mapper.tags", ["inn", "shop"])
    assert _ran(p) == ["say hit"]


def test_mixed_gmcp_and_state_conditions(tmp_path: Path) -> None:
    p = _plugin(tmp_path)
    store = _with_state(p)
    p._api_action_add("both", "", "say both", when=["room.info.num=5", f"{ROOM_STATE}=5"])
    assert sorted(p.registered) == sorted([CLIENT, ROOM])
    _gmcp(p, "room.info", {"num": 5})
    assert _ran(p) == []
    _publish(p, store, "client.mapper.room.current", "5")
    assert _ran(p) == ["say both"]


def test_state_value_renders_in_the_command(tmp_path: Path) -> None:
    p = _plugin(tmp_path)
    store = _with_state(p)
    p._api_action_add("r", "", f"say at %<{ROOM_STATE}>", when=[f"{ROOM_STATE}=5"])
    _publish(p, store, "client.mapper.room.current", "5")
    assert _ran(p) == ["say at 5"]


def test_values_command(tmp_path: Path) -> None:
    p = _plugin(tmp_path, {"match": ""})
    p.api.table["libs.state:state.value.list"] = lambda: {
        "client.mapper.room.current": ("5", "plugins.client.mapper"),
        "client.mapper.tags": (["a@b"], "plugins.client.mapper"),
    }
    result = p._command_values()
    assert result.message == [
        "Published values: 2",
        "client.mapper.room.current = 5  (plugins.client.mapper)",
        'client.mapper.tags = ["a@@b"]  (plugins.client.mapper)',
    ]


def test_values_command_filter_and_empty(tmp_path: Path) -> None:
    args = {"match": "tags"}
    p = _plugin(tmp_path, args)
    p.api.table["libs.state:state.value.list"] = lambda: {"client.mapper.room.current": ("5", "o")}
    assert p._command_values().message == ["No published values"]
    args["match"] = "room"
    assert p._command_values().message[0] == "Published values: 1"
