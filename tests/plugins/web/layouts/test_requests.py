"""The layout requests: each operation, the limits, the codes and view-only (#918)."""

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from bastproxy.plugins.core.web.libs._request import Requests, RequestTable
from bastproxy.plugins.core.web.libs._ws import SocketHub
from bastproxy.plugins.web.layouts.libs._requests import (
    MAX_LAYOUT_BYTES,
    LayoutRequests,
    check_layout,
)
from bastproxy.plugins.web.layouts.libs._store import MAX_LAYOUT_DEPTH, LayoutError, LayoutStore

OWNER = "plugins.web.layouts"
LAYOUT = {"windows": [{"id": "a"}]}


class FakeConnection:
    id = "c1"

    def __init__(self, view_only: bool = False) -> None:
        self.sent: list[dict[str, Any]] = []
        self.view_only = view_only

    def send(self, message: dict[str, Any]) -> bool:
        self.sent.append(message)
        return True


class Env:
    """The layouts requests registered in a real request table, as the plugin does."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.store = LayoutStore(path)
        self.hub = SocketHub()
        self.table = RequestTable()
        Requests(self.hub, lambda: self.table)
        for name, (handler, view_only) in LayoutRequests(self.store).table().items():
            self.table.add(OWNER, name, handler, view_only=view_only)
        self.counter = 0

    async def call(
        self, name: str, data: dict[str, Any] | None = None, *, view_only: bool = False
    ) -> dict[str, Any]:
        self.counter += 1
        connection = FakeConnection(view_only)
        message: dict[str, Any] = {
            "v": 1,
            "type": "request",
            "id": self.counter,
            "name": f"web.layouts.{name}",
        }
        if data is not None:
            message["data"] = data
        handler: Any = self.hub.handlers["request"]
        result = handler(connection, message)
        if asyncio.iscoroutine(result):
            await result
        (reply,) = connection.sent
        return reply


@pytest.fixture
def env(tmp_path: Path) -> Env:
    return Env(tmp_path / "layouts.json")


def code(reply: dict[str, Any]) -> str:
    assert reply["ok"] is False, reply
    return str(reply["code"])


async def test_save_then_list_and_load(env: Env) -> None:
    saved = await env.call("save", {"name": "Combat", "layout": LAYOUT})
    assert saved["ok"] is True
    assert saved["data"]["name"] == "Combat"
    assert isinstance(saved["data"]["updated"], float)
    listed = await env.call("list")
    assert listed["data"] == {
        "layouts": [{"name": "Combat", "updated": saved["data"]["updated"], "default": False}],
        "default": None,
    }
    loaded = await env.call("load", {"name": "Combat"})
    assert loaded["data"] == {
        "name": "Combat",
        "layout": LAYOUT,
        "updated": saved["data"]["updated"],
    }


async def test_load_without_a_name_returns_the_default(env: Env) -> None:
    await env.call("save", {"name": "a", "layout": LAYOUT})
    await env.call("save", {"name": "b", "layout": {"k": 2}})
    assert (await env.call("default", {"name": "b"}))["data"] == {"default": "b"}
    loaded = await env.call("load")
    assert (loaded["data"]["name"], loaded["data"]["layout"]) == ("b", {"k": 2})
    named = await env.call("load", {"name": "a"})
    assert named["data"]["name"] == "a"
    assert (await env.call("list"))["data"]["default"] == "b"


async def test_load_with_no_default_and_no_name_is_empty_not_an_error(env: Env) -> None:
    reply = await env.call("load")
    assert reply["ok"] is True
    assert reply["data"] == {"name": None, "layout": None, "updated": None}


async def test_a_null_name_loads_the_default(env: Env) -> None:
    await env.call("save", {"name": "a", "layout": LAYOUT})
    await env.call("default", {"name": "a"})
    assert (await env.call("load", {"name": None}))["data"]["name"] == "a"


async def test_load_of_an_unknown_layout(env: Env) -> None:
    assert code(await env.call("load", {"name": "zz"})) == "unknown_layout"


async def test_default_can_be_cleared(env: Env) -> None:
    await env.call("save", {"name": "a", "layout": LAYOUT})
    await env.call("default", {"name": "a"})
    assert (await env.call("default", {"name": None}))["data"] == {"default": None}
    assert (await env.call("list"))["data"]["default"] is None


async def test_default_errors(env: Env) -> None:
    assert code(await env.call("default", {})) == "bad_request"
    assert code(await env.call("default", {"name": "zz"})) == "unknown_layout"
    assert code(await env.call("default", {"name": " bad"})) == "bad_name"


async def test_rename_and_delete(env: Env) -> None:
    await env.call("save", {"name": "a", "layout": LAYOUT})
    await env.call("save", {"name": "b", "layout": LAYOUT})
    await env.call("default", {"name": "a"})
    assert (await env.call("rename", {"name": "a", "new_name": "c"}))["data"] == {"name": "c"}
    assert (await env.call("list"))["data"]["default"] == "c"
    assert code(await env.call("rename", {"name": "c", "new_name": "b"})) == "name_taken"
    assert code(await env.call("rename", {"name": "zz", "new_name": "d"})) == "unknown_layout"
    assert code(await env.call("rename", {"name": "c"})) == "bad_request"
    assert code(await env.call("rename", {"name": "c", "new_name": ""})) == "bad_name"
    assert (await env.call("delete", {"name": "c"}))["data"] == {"name": "c"}
    assert code(await env.call("delete", {"name": "c"})) == "unknown_layout"
    assert (await env.call("list"))["data"]["default"] is None


async def test_save_replaces_the_layout_of_the_same_name(env: Env) -> None:
    await env.call("save", {"name": "a", "layout": LAYOUT})
    await env.call("save", {"name": "a", "layout": {"new": 1}})
    assert (await env.call("load", {"name": "a"}))["data"]["layout"] == {"new": 1}


@pytest.mark.parametrize("name", ["", " a", "a ", "x" * 65, "a\nb", 5])
async def test_a_bad_name_is_refused(env: Env, name: Any) -> None:
    assert code(await env.call("save", {"name": name, "layout": LAYOUT})) == "bad_name"
    assert code(await env.call("load", {"name": name})) == "bad_name"


async def test_a_missing_name_or_layout_is_bad_request(env: Env) -> None:
    assert code(await env.call("save", {"layout": LAYOUT})) == "bad_request"
    assert code(await env.call("save", {"name": "a"})) == "bad_request"
    assert code(await env.call("delete", {})) == "bad_request"
    assert code(await env.call("delete")) == "bad_request"


@pytest.mark.parametrize("layout", [[], "x", 5, None, True])
async def test_a_layout_that_is_not_an_object_is_bad_layout(env: Env, layout: Any) -> None:
    assert code(await env.call("save", {"name": "a", "layout": layout})) == "bad_layout"
    assert env.store.names() == []


def test_the_size_limit_is_checked_on_the_compact_utf8_text() -> None:
    # {"k":"..."} is 8 bytes of structure; each ü is 2 bytes
    overhead = len('{"k":""}')
    fits = {"k": "ü" * ((MAX_LAYOUT_BYTES - overhead) // 2)}
    assert len(json.dumps(fits, separators=(",", ":"), ensure_ascii=False).encode()) == (
        MAX_LAYOUT_BYTES
    )
    check_layout(fits)
    over = {"k": "ü" * ((MAX_LAYOUT_BYTES - overhead) // 2) + "a"}
    with pytest.raises(LayoutError) as err:
        check_layout(over)
    assert err.value.code == "layout_too_large"


async def test_an_oversized_layout_is_refused_and_not_stored(env: Env) -> None:
    big = {"k": "x" * MAX_LAYOUT_BYTES}
    assert code(await env.call("save", {"name": "a", "layout": big})) == "layout_too_large"
    exact = {"k": "x" * (MAX_LAYOUT_BYTES - len('{"k":""}'))}
    assert (await env.call("save", {"name": "a", "layout": exact}))["ok"] is True


@pytest.mark.parametrize("value", [float("nan"), float("inf"), float("-inf")])
async def test_a_layout_that_is_not_strict_json_is_not_json(env: Env, value: float) -> None:
    reply = await env.call("save", {"name": "a", "layout": {"x": value}})
    assert code(reply) == "not_json"
    assert env.store.names() == []
    assert not env.path.exists()


def nested_layout(depth: int) -> dict[str, Any]:
    """A layout of exactly ``depth`` levels, the top-level object being level 1."""
    layout: dict[str, Any] = {}
    node = layout
    for _ in range(depth - 1):
        node["a"] = {}
        node = node["a"]
    return layout


async def test_a_layout_at_the_depth_limit_saves_and_loads_again(env: Env) -> None:
    layout = nested_layout(MAX_LAYOUT_DEPTH)
    assert (await env.call("save", {"name": "a", "layout": layout}))["ok"] is True
    assert Env(env.path).store.get("a")["layout"] == layout
    assert (await env.call("load", {"name": "a"}))["data"]["layout"] == layout


async def test_a_layout_deeper_than_the_limit_is_refused_and_not_stored(env: Env) -> None:
    reply = await env.call("save", {"name": "a", "layout": nested_layout(MAX_LAYOUT_DEPTH + 1)})
    assert code(reply) == "layout_too_deep"
    assert env.store.names() == []
    assert not env.path.exists()


def test_check_layout_counts_list_nesting() -> None:
    check_layout({"k": _wrap(MAX_LAYOUT_DEPTH - 1)})
    with pytest.raises(LayoutError) as err:
        check_layout({"k": _wrap(MAX_LAYOUT_DEPTH)})
    assert err.value.code == "layout_too_deep"


def _wrap(depth: int) -> Any:
    """``depth`` lists nested in each other."""
    value: Any = []
    for _ in range(depth - 1):
        value = [value]
    return value


def test_check_layout_refuses_a_very_deep_layout_without_recursing() -> None:
    with pytest.raises(LayoutError) as err:
        check_layout(nested_layout(3000))
    assert err.value.code == "layout_too_deep"


async def test_the_layout_cap(env: Env) -> None:
    for number in range(50):
        assert (await env.call("save", {"name": f"n{number}", "layout": LAYOUT}))["ok"]
    assert code(await env.call("save", {"name": "extra", "layout": LAYOUT})) == "too_many_layouts"
    assert (await env.call("save", {"name": "n0", "layout": {"k": 1}}))["ok"]


async def test_a_failed_write_is_save_failed_and_changes_nothing(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    await env.call("save", {"name": "a", "layout": LAYOUT})

    def fail(*_args: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr("os.replace", fail)
    assert code(await env.call("save", {"name": "b", "layout": LAYOUT})) == "save_failed"
    monkeypatch.undo()
    assert [n["name"] for n in (await env.call("list"))["data"]["layouts"]] == ["a"]


async def test_a_default_client_with_no_layout_of_its_own_gets_the_default(env: Env) -> None:
    await env.call("save", {"name": "home", "layout": LAYOUT})
    await env.call("default", {"name": "home"})
    other_view = await env.call("load", view_only=True)
    assert other_view["data"]["layout"] == LAYOUT


async def test_a_view_only_session_can_list_and_load_but_not_change(env: Env) -> None:
    await env.call("save", {"name": "a", "layout": LAYOUT})
    before = env.path.read_bytes()
    assert (await env.call("list", view_only=True))["ok"] is True
    assert (await env.call("load", {"name": "a"}, view_only=True))["ok"] is True
    for name, data in (
        ("save", {"name": "b", "layout": LAYOUT}),
        ("rename", {"name": "a", "new_name": "c"}),
        ("delete", {"name": "a"}),
        ("default", {"name": "a"}),
    ):
        reply = await env.call(name, data, view_only=True)
        assert (reply["type"], reply["code"], reply["for"]) == ("error", "view_only", "request")
    assert env.path.read_bytes() == before


async def test_layouts_survive_a_new_store_on_the_same_file(env: Env) -> None:
    await env.call("save", {"name": "a", "layout": LAYOUT})
    await env.call("default", {"name": "a"})
    again = Env(env.path)
    assert (await again.call("load"))["data"]["layout"] == LAYOUT
