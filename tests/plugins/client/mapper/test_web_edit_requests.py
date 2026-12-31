"""The mapper's web requests that edit rooms and exits and run room actions (#1208)."""

import asyncio
import logging
from pathlib import Path
from typing import Any

import pytest

from bastproxy.plugins.client.mapper.plugin._mapper import MapperPlugin
from bastproxy.plugins.core.web.libs._request import Requests, RequestTable
from bastproxy.plugins.core.web.libs._ws import SocketHub

from .conftest import Harness, exits_of

NAMES = ["exitchange", "exitrename", "ignoreexits", "exitdel", "purge", "actions", "action"]
ADAPTER = "plugins.test.adapter"
SECRET = "secret-exception-text"


class Registry:
    """Stands in for ``web.request.add``: keeps what the mapper registers."""

    def __init__(self) -> None:
        self.table = RequestTable()
        self.view_only: dict[str, bool] = {}

    def add(self, owner: str, name: str, handler: Any, *, view_only: bool = False) -> str:
        self.view_only[name] = view_only
        return self.table.add(owner, name, handler, view_only=view_only)


class Recorder:
    """The provider changes the plugin raised."""

    def __init__(self) -> None:
        self.names: list[str] = []


@pytest.fixture
def registry(test_map: Harness) -> Registry:
    reg = Registry()
    plugin = test_map.plugin
    plugin.api.table["plugins.core.web:web.request.add"] = reg.add
    MapperPlugin._phook_add_web_edit_requests(plugin)
    return reg


@pytest.fixture
def changes(test_map: Harness) -> Recorder:
    rec = Recorder()
    plugin = test_map.plugin
    plugin.web_providers = {"room", "local", "area"}
    plugin.api.table["plugins.core.web:web.provider.changed.raise"] = lambda _o, name: (
        rec.names.append(name)
    )
    return rec


def call(registry: Registry, name: str, **data: Any) -> dict[str, Any]:
    handler: Any = registry.table.get(f"client.mapper.{name}").handler  # type: ignore[union-attr]
    result: dict[str, Any] = handler(data, {"view_only": False, "connection": "c1"})
    return result


def fails(result: dict[str, Any], code: str) -> None:
    assert result["ok"] is False
    assert result["code"] == code


def lock_adapter(h: Harness, calls: list[Any] | None = None) -> dict[str, int]:
    """Register a made-up lock adapter; the stored levels are by room and exit."""
    levels: dict[str, int] = {"A:s": 3}

    def callback(uid: str, args: dict[str, Any]) -> tuple[bool, str]:
        if calls is not None:
            calls.append((uid, args))
        if args["level"] > 200:
            return False, "level too high"
        levels[f"{uid}:{args['exit']}"] = args["level"]
        return True, f"locked {args['exit']} at {args['level']}"

    def current(room: dict[str, Any]) -> dict[str, Any]:
        return {
            e["dir"]: {"level": levels.get(f"{room['uid']}:{e['dir']}", 0)} for e in room["exits"]
        }

    assert h.plugin._api_room_action_register(
        ADAPTER,
        "lockexit",
        "Change exit level lock",
        callback,
        args=[{"name": "exit", "type": "exit"}, {"name": "level", "type": "int", "min": 0}],
        current=current,
    )
    return levels


def test_the_hook_registers_the_seven_requests_not_for_view_only(registry: Registry) -> None:
    assert registry.view_only == dict.fromkeys(NAMES, False)
    assert registry.table.names() == sorted(f"client.mapper.{n}" for n in NAMES)


class _Connection:
    id = "c1"

    def __init__(self) -> None:
        self.view_only = True
        self.sent: list[dict[str, Any]] = []

    def send(self, message: dict[str, Any]) -> bool:
        self.sent.append(message)
        return True


async def test_a_view_only_session_is_refused_and_nothing_changes(
    test_map: Harness, registry: Registry
) -> None:
    plugin = test_map.plugin
    ran: list[Any] = []
    lock_adapter(test_map, ran)
    before = [e.to_dict() for e in exits_of(plugin.graph, "A")]
    hub = SocketHub()
    Requests(hub, lambda: registry.table)
    connection = _Connection()
    data = {
        "uid": "A",
        "dir": "enter portal",
        "touid": "B",
        "new": "x",
        "on": True,
        "action": "lockexit",
        "args": {"exit": "n", "level": 4},
    }
    for index, name in enumerate(NAMES):
        handler: Any = hub.handlers["request"]
        result = handler(
            connection,
            {
                "v": 1,
                "type": "request",
                "id": str(index),
                "name": f"client.mapper.{name}",
                "data": data,
            },
        )
        if asyncio.iscoroutine(result):
            await result
    assert [m["code"] for m in connection.sent] == ["view_only"] * len(NAMES)
    assert ran == []
    assert [e.to_dict() for e in exits_of(plugin.graph, "A")] == before
    assert plugin.store.get_room("A")["flags"] == []
    assert list(Path(plugin.store.backup_path("x")).parent.glob("*before-purge*")) == []


# exitchange


def test_exitchange(test_map: Harness, registry: Registry) -> None:
    plugin = test_map.plugin
    result = call(registry, "exitchange", uid="A", dir="n", touid="C")
    assert result["ok"] is True
    data = result["data"]
    assert data["uid"] == "A"
    assert data["changed"] is True
    assert data["exit"]["touid"] == "C"
    assert data["exit"]["dir"] == "n"
    stored = plugin.store.get_exit("A", "n")
    assert stored is not None
    assert stored.touid == "C"
    assert next(e for e in exits_of(plugin.graph, "A") if e.dir == "n").touid == "C"


def test_exitchange_again_changes_nothing(test_map: Harness, registry: Registry) -> None:
    result = call(registry, "exitchange", uid="A", dir="n", touid="B")
    assert result["ok"] is True
    assert result["data"]["changed"] is False


def test_exitchange_refusals(test_map: Harness, registry: Registry) -> None:
    fails(call(registry, "exitchange", uid="Z", dir="n", touid="B"), "unknown_room")
    fails(call(registry, "exitchange", uid="*", dir="n", touid="B"), "unknown_room")
    fails(call(registry, "exitchange", uid="A", dir="n", touid="Z"), "unknown_room")
    fails(call(registry, "exitchange", uid="A", dir="n", touid="-1"), "unknown_room")
    fails(call(registry, "exitchange", uid="A", dir="up", touid="B"), "unknown_exit")
    fails(call(registry, "exitchange", uid="A", dir="N", touid="B"), "unknown_exit")


# exitrename


def test_exitrename(test_map: Harness, registry: Registry) -> None:
    plugin = test_map.plugin
    result = call(registry, "exitrename", uid="A", dir="enter portal", new="  go portal ")
    assert result["ok"] is True
    assert result["data"]["changed"] is True
    assert result["data"]["exit"]["dir"] == "go portal"
    assert result["data"]["exit"]["touid"] == "C"
    assert plugin.store.get_exit("A", "enter portal") is None
    assert plugin.store.get_exit("A", "go portal") is not None
    assert {e.dir for e in exits_of(plugin.graph, "A")} == {"n", "s", "go portal"}


def test_exitrename_same_name_changes_nothing(test_map: Harness, registry: Registry) -> None:
    result = call(registry, "exitrename", uid="A", dir="enter portal", new="enter portal")
    assert result["data"]["changed"] is False


def test_exitrename_refusals(test_map: Harness, registry: Registry) -> None:
    fails(call(registry, "exitrename", uid="Z", dir="x", new="y"), "unknown_room")
    fails(call(registry, "exitrename", uid="A", dir="up", new="y"), "unknown_exit")
    fails(call(registry, "exitrename", uid="A", dir="n", new="y"), "plain_exit")
    fails(call(registry, "exitrename", uid="A", dir="enter portal", new="s"), "plain_exit")
    fails(call(registry, "exitrename", uid="A", dir="enter portal", new="   "), "bad_name")
    call(registry, "exitchange", uid="A", dir="s", touid="E")
    test_map.plugin._api_exit_add("A", "other", "B")
    fails(call(registry, "exitrename", uid="A", dir="enter portal", new="other"), "exit_exists")


# ignoreexits


def test_ignoreexits(test_map: Harness, registry: Registry) -> None:
    plugin = test_map.plugin
    on = call(registry, "ignoreexits", uid="A", on=True)
    assert on == {"ok": True, "data": {"uid": "A", "on": True, "changed": True}}
    assert "ignoreexits" in plugin.store.get_room("A")["flags"]
    again = call(registry, "ignoreexits", uid="A", on=True)
    assert again["data"]["changed"] is False
    off = call(registry, "ignoreexits", uid="A", on=False)
    assert off["data"] == {"uid": "A", "on": False, "changed": True}
    assert plugin.store.get_room("A")["flags"] == []


def test_ignoreexits_unknown_room(test_map: Harness, registry: Registry) -> None:
    fails(call(registry, "ignoreexits", uid="Z", on=True), "unknown_room")


# exitdel


def test_exitdel(test_map: Harness, registry: Registry) -> None:
    plugin = test_map.plugin
    result = call(registry, "exitdel", uid="A", dir="enter portal")
    assert result["ok"] is True
    assert result["data"]["uid"] == "A"
    assert result["data"]["exit"]["dir"] == "enter portal"
    assert result["data"]["exit"]["touid"] == "C"
    assert plugin.store.get_exit("A", "enter portal") is None
    assert {e.dir for e in exits_of(plugin.graph, "A")} == {"n", "s"}


def test_exitdel_refusals(test_map: Harness, registry: Registry) -> None:
    fails(call(registry, "exitdel", uid="Z", dir="n"), "unknown_room")
    fails(call(registry, "exitdel", uid="A", dir="up"), "unknown_exit")


# purge


def test_purge_backs_up_then_removes(test_map: Harness, registry: Registry) -> None:
    plugin = test_map.plugin
    result = call(registry, "purge", uid="D")
    assert result["ok"] is True
    backup = result["data"]["backup"]
    assert result["data"]["uid"] == "D"
    assert backup == Path(backup).name
    assert backup.startswith("map_before-purge-")
    assert Path(plugin.store.backup_path("x")).parent.joinpath(backup).exists()
    assert plugin.store.get_room("D") is None
    assert not plugin.graph.has_room("D")


@pytest.mark.parametrize("uid", ["*", "**", "-1", "Z"])
def test_purge_unknown_rooms(test_map: Harness, registry: Registry, uid: str) -> None:
    fails(call(registry, "purge", uid=uid), "unknown_room")


def test_purge_backup_failure_deletes_nothing(test_map: Harness, registry: Registry) -> None:
    plugin = test_map.plugin
    plugin.store.backup = lambda name: None
    fails(call(registry, "purge", uid="D"), "backup_failed")
    assert plugin.store.get_room("D") is not None
    assert plugin.graph.has_room("D")


def test_purge_command_still_works(test_map: Harness) -> None:
    plugin = test_map.plugin
    test_map.args = {"room": "D", "area": None}
    result = plugin._command_purge()
    assert result.success is True
    assert result.message[0] == "room D removed"
    assert result.message[1].startswith("backup: ")
    assert plugin.store.get_room("D") is None


# bad requests

BAD_TEXT: list[Any] = [None, "", 5, ["a"], "x" * 1001, "a\nb", "a\x00b", "a\ud800b"]


@pytest.mark.parametrize("bad", BAD_TEXT)
@pytest.mark.parametrize("field", ["uid", "dir", "touid"])
def test_exitchange_bad_values(test_map: Harness, registry: Registry, field: str, bad: Any) -> None:
    data: dict[str, Any] = {"uid": "A", "dir": "n", "touid": "C"}
    data[field] = bad
    before = test_map.plugin.store.get_exit("A", "n")
    fails(call(registry, "exitchange", **data), "bad_request")
    assert test_map.plugin.store.get_exit("A", "n") == before


@pytest.mark.parametrize("bad", BAD_TEXT)
@pytest.mark.parametrize("name", ["exitrename", "exitdel", "ignoreexits", "purge", "action"])
def test_bad_uid_everywhere(test_map: Harness, registry: Registry, name: str, bad: Any) -> None:
    fails(
        call(registry, name, uid=bad, dir="n", new="x", on=True, action="lockexit"),
        "bad_request",
    )


@pytest.mark.parametrize("bad", BAD_TEXT)
def test_exitrename_bad_new(test_map: Harness, registry: Registry, bad: Any) -> None:
    fails(call(registry, "exitrename", uid="A", dir="enter portal", new=bad), "bad_request")


@pytest.mark.parametrize("bad", [None, 1, "true", "", [True]])
def test_ignoreexits_bad_on(test_map: Harness, registry: Registry, bad: Any) -> None:
    fails(call(registry, "ignoreexits", uid="A", on=bad), "bad_request")
    handler: Any = registry.table.get("client.mapper.ignoreexits").handler  # type: ignore[union-attr]
    fails(handler({"uid": "A"}, {}), "bad_request")


@pytest.mark.parametrize("bad", BAD_TEXT)
def test_action_bad_name(test_map: Harness, registry: Registry, bad: Any) -> None:
    fails(call(registry, "action", uid="A", action=bad), "bad_request")


@pytest.mark.parametrize("bad", [None, 5, "x", [1]])
def test_action_bad_args(test_map: Harness, registry: Registry, bad: Any) -> None:
    lock_adapter(test_map)
    fails(call(registry, "action", uid="A", action="lockexit", args=bad), "bad_request")


# actions


def test_actions_without_any(test_map: Harness, registry: Registry) -> None:
    assert call(registry, "actions") == {"ok": True, "data": {"actions": []}}


def test_actions_without_uid_has_no_current(test_map: Harness, registry: Registry) -> None:
    lock_adapter(test_map)
    result = call(registry, "actions")
    assert result["data"]["actions"] == [
        {
            "name": "lockexit",
            "label": "Change exit level lock",
            "args": [
                {"name": "exit", "label": "exit", "type": "exit", "required": True},
                {"name": "level", "label": "level", "type": "int", "required": True, "min": 0},
            ],
        }
    ]


def test_actions_with_uid_has_current(test_map: Harness, registry: Registry) -> None:
    lock_adapter(test_map)
    result = call(registry, "actions", uid="A")
    assert result["data"]["actions"][0]["current"] == {
        "n": {"level": 0},
        "s": {"level": 3},
        "enter portal": {"level": 0},
    }
    fails(call(registry, "actions", uid="Z"), "unknown_room")
    fails(call(registry, "actions", uid=5), "bad_request")


@pytest.mark.parametrize("kind", ["raises", "not_dict", "not_json"])
def test_actions_with_a_failing_current(
    test_map: Harness, registry: Registry, kind: str, caplog: pytest.LogCaptureFixture
) -> None:
    def current(room: dict[str, Any]) -> Any:
        if kind == "raises":
            raise RuntimeError(SECRET)
        return [1] if kind == "not_dict" else {"x": object()}

    test_map.plugin._api_room_action_register(
        ADAPTER, "act", "Act", lambda u, a: (True, ""), current=current
    )
    with caplog.at_level(logging.ERROR):
        result = call(registry, "actions", uid="A")
    assert result["ok"] is True
    assert result["data"]["actions"][0]["current"] is None
    assert "current callback" in caplog.text
    assert ADAPTER in caplog.text


def test_an_action_without_current_has_no_current_key(
    test_map: Harness, registry: Registry
) -> None:
    test_map.plugin._api_room_action_register(ADAPTER, "act", "Act", lambda u, a: (True, ""))
    assert "current" not in call(registry, "actions", uid="A")["data"]["actions"][0]


# action


def test_action_runs_the_adapter(test_map: Harness, registry: Registry) -> None:
    calls: list[Any] = []
    levels = lock_adapter(test_map, calls)
    result = call(registry, "action", uid="A", action="lockexit", args={"exit": "n", "level": 7})
    assert result == {
        "ok": True,
        "data": {"uid": "A", "action": "lockexit", "message": "locked n at 7"},
    }
    assert calls == [("A", {"exit": "n", "level": 7})]
    assert levels["A:n"] == 7
    after = call(registry, "actions", uid="A")["data"]["actions"][0]["current"]
    assert after["n"] == {"level": 7}


def test_action_refusals_before_the_callback(test_map: Harness, registry: Registry) -> None:
    calls: list[Any] = []
    lock_adapter(test_map, calls)
    good = {"exit": "n", "level": 7}
    fails(call(registry, "action", uid="A", action="nothing", args=good), "unknown_action")
    fails(call(registry, "action", uid="A", action="lockexit", args={"exit": "n"}), "bad_request")
    fails(
        call(registry, "action", uid="A", action="lockexit", args={**good, "x": 1}), "bad_request"
    )
    fails(
        call(registry, "action", uid="A", action="lockexit", args={"exit": "n", "level": -1}),
        "bad_request",
    )
    fails(
        call(registry, "action", uid="A", action="lockexit", args={"exit": "n", "level": True}),
        "bad_request",
    )
    fails(call(registry, "action", uid="Z", action="lockexit", args=good), "unknown_room")
    fails(call(registry, "action", uid="-1", action="lockexit", args=good), "unknown_room")
    fails(
        call(registry, "action", uid="A", action="lockexit", args={"exit": "up", "level": 1}),
        "unknown_exit",
    )
    assert calls == []


@pytest.mark.parametrize("bad", ["a\nb", "a\x00b", "a\ud800b"])
@pytest.mark.parametrize("arg", ["exit", "note"])
def test_action_refuses_control_characters_in_args(
    test_map: Harness, registry: Registry, arg: str, bad: str
) -> None:
    calls: list[Any] = []

    def callback(uid: str, args: dict[str, Any]) -> tuple[bool, str]:
        calls.append(args)
        return True, "ok"

    test_map.plugin._api_room_action_register(
        ADAPTER,
        "act",
        "Act",
        callback,
        args=[
            {"name": "exit", "type": "exit"},
            {"name": "note", "type": "text", "required": False},
        ],
    )
    args = {"exit": "n", "note": "x"}
    args[arg] = bad
    fails(call(registry, "action", uid="A", action="act", args=args), "bad_request")
    assert calls == []


def test_action_args_default_to_empty(test_map: Harness, registry: Registry) -> None:
    test_map.plugin._api_room_action_register(ADAPTER, "ping", "Ping", lambda u, a: (True, str(a)))
    result = call(registry, "action", uid="A", action="ping")
    assert result["data"]["message"] == "{}"


def test_action_refused_by_the_adapter(test_map: Harness, registry: Registry) -> None:
    lock_adapter(test_map)
    result = call(registry, "action", uid="A", action="lockexit", args={"exit": "n", "level": 201})
    fails(result, "refused")
    assert result["message"] == "level too high"


@pytest.mark.parametrize("kind", ["raises", "none", "short", "bad_bool", "bad_text"])
def test_action_failed_hides_the_exception(
    test_map: Harness, registry: Registry, kind: str, caplog: pytest.LogCaptureFixture
) -> None:
    def callback(uid: str, args: dict[str, Any]) -> Any:
        if kind == "raises":
            raise RuntimeError(SECRET)
        return {
            "none": None,
            "short": (True,),
            "bad_bool": ("yes", "m"),
            "bad_text": (True, 5),
        }[kind]

    test_map.plugin._api_room_action_register(ADAPTER, "act", "Act", callback)
    with caplog.at_level(logging.ERROR):
        result = call(registry, "action", uid="A", action="act")
    fails(result, "action_failed")
    assert SECRET not in str(result)
    assert "act" in caplog.text
    assert ADAPTER in caplog.text
    if kind == "raises":
        assert SECRET in caplog.text


def test_unloading_the_adapter_removes_its_action(test_map: Harness, registry: Registry) -> None:
    lock_adapter(test_map)
    plugin = test_map.plugin
    plugin.api.table["plugins.core.events:event.current.record.get"] = lambda: {
        "plugin_id": ADAPTER
    }
    plugin._eventcb_plugin_unloaded()
    fails(
        call(registry, "action", uid="A", action="lockexit", args={"exit": "n", "level": 1}),
        "unknown_action",
    )


# the providers follow an edit of another room


def test_an_edit_of_another_room_updates_the_providers(
    test_map: Harness, registry: Registry, changes: Recorder
) -> None:
    test_map.plugin.current_room = "C"
    call(registry, "exitchange", uid="A", dir="n", touid="C")
    assert "room" in changes.names
    assert "local" in changes.names


def test_each_edit_updates_the_providers_only_when_it_changed(
    test_map: Harness, registry: Registry, changes: Recorder
) -> None:
    test_map.plugin.current_room = "C"
    lock_adapter(test_map)
    steps: list[tuple[str, dict[str, Any]]] = [
        ("exitrename", {"uid": "A", "dir": "enter portal", "new": "go"}),
        ("ignoreexits", {"uid": "A", "on": True}),
        ("exitdel", {"uid": "A", "dir": "s"}),
        ("action", {"uid": "A", "action": "lockexit", "args": {"exit": "n", "level": 1}}),
        ("purge", {"uid": "E"}),
    ]
    for name, data in steps:
        changes.names.clear()
        assert call(registry, name, **data)["ok"] is True
        assert changes.names[:2] == ["room", "local"], name
    unchanged: list[tuple[str, dict[str, Any]]] = [
        ("exitchange", {"uid": "A", "dir": "n", "touid": "B"}),
        ("exitrename", {"uid": "A", "dir": "go", "new": "go"}),
        ("ignoreexits", {"uid": "A", "on": True}),
    ]
    for name, data in unchanged:
        changes.names.clear()
        assert call(registry, name, **data)["data"]["changed"] is False
        assert changes.names == [], name
    changes.names.clear()
    fails(call(registry, "exitdel", uid="A", dir="up"), "unknown_exit")
    assert changes.names == []


def test_an_edit_of_the_current_room_notifies_once(
    test_map: Harness, registry: Registry, changes: Recorder
) -> None:
    test_map.plugin.current_room = "A"
    call(registry, "exitchange", uid="A", dir="n", touid="C")
    assert changes.names.count("room") == 1
