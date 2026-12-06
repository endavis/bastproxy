"""The layout store: operations, persistence, the atomic write and a corrupt file (#918)."""

import json
import os
import stat
import sys
from pathlib import Path
from typing import Any

import pytest

from bastproxy.plugins.web.layouts.libs._store import (
    MAX_LAYOUT_DEPTH,
    MAX_LAYOUTS,
    MAX_NAME_LENGTH,
    LayoutError,
    LayoutStore,
    check_name,
    layout_depth,
)

LAYOUT = {"windows": [{"id": "a", "x": 1}]}


@pytest.fixture
def path(tmp_path: Path) -> Path:
    return tmp_path / "data" / "layouts.json"


def make(path: Path) -> LayoutStore:
    clock = iter(range(100, 10000))
    return LayoutStore(path, lambda: float(next(clock)))


def test_a_new_store_is_empty_and_writes_no_file(path: Path) -> None:
    store = make(path)
    assert store.names() == []
    assert store.default is None
    assert not path.exists()


def test_save_get_and_list(path: Path) -> None:
    store = make(path)
    assert store.save("b", LAYOUT) == 100.0
    store.save("a", {"k": 1})
    assert store.get("b") == {"layout": LAYOUT, "updated": 100.0}
    assert store.names() == [
        {"name": "a", "updated": 101.0, "default": False},
        {"name": "b", "updated": 100.0, "default": False},
    ]


def test_save_replaces_a_layout_of_the_same_name(path: Path) -> None:
    store = make(path)
    store.save("a", LAYOUT)
    store.save("a", {"new": True})
    assert store.get("a")["layout"] == {"new": True}
    assert len(store.names()) == 1


def test_get_of_an_unknown_layout_is_refused(path: Path) -> None:
    with pytest.raises(LayoutError) as err:
        make(path).get("nope")
    assert err.value.code == "unknown_layout"


def test_rename_keeps_the_layout_and_the_default(path: Path) -> None:
    store = make(path)
    store.save("a", LAYOUT)
    store.set_default("a")
    store.rename("a", "b")
    assert store.get("b")["layout"] == LAYOUT
    assert store.default == "b"
    with pytest.raises(LayoutError):
        store.get("a")


def test_rename_to_itself_changes_nothing(path: Path) -> None:
    store = make(path)
    store.save("a", LAYOUT)
    store.rename("a", "a")
    assert [n["name"] for n in store.names()] == ["a"]


def test_rename_errors(path: Path) -> None:
    store = make(path)
    store.save("a", LAYOUT)
    store.save("b", LAYOUT)
    with pytest.raises(LayoutError) as taken:
        store.rename("a", "b")
    assert taken.value.code == "name_taken"
    with pytest.raises(LayoutError) as unknown:
        store.rename("zz", "c")
    assert unknown.value.code == "unknown_layout"


def test_delete_clears_the_default_when_it_was_the_default(path: Path) -> None:
    store = make(path)
    store.save("a", LAYOUT)
    store.save("b", LAYOUT)
    store.set_default("a")
    store.delete("b")
    assert store.default == "a"
    store.delete("a")
    assert store.default is None
    assert store.names() == []
    with pytest.raises(LayoutError) as err:
        store.delete("a")
    assert err.value.code == "unknown_layout"


def test_default_can_be_set_and_cleared(path: Path) -> None:
    store = make(path)
    store.save("a", LAYOUT)
    store.set_default("a")
    assert store.names()[0]["default"] is True
    store.set_default(None)
    assert store.default is None
    with pytest.raises(LayoutError) as err:
        store.set_default("zz")
    assert err.value.code == "unknown_layout"


def test_the_cap_refuses_a_new_name_but_not_a_replacement(path: Path) -> None:
    store = make(path)
    for number in range(MAX_LAYOUTS):
        store.save(f"n{number}", LAYOUT)
    with pytest.raises(LayoutError) as err:
        store.save("one more", LAYOUT)
    assert err.value.code == "too_many_layouts"
    store.save("n0", {"again": 1})
    assert len(store.names()) == MAX_LAYOUTS


def test_layouts_and_the_default_survive_a_new_store(path: Path) -> None:
    store = make(path)
    store.save("a", LAYOUT)
    store.save("b", {"k": "ü"})
    store.set_default("b")
    again = make(path)
    assert again.default == "b"
    assert again.get("a") == {"layout": LAYOUT, "updated": 100.0}
    assert again.get("b")["layout"] == {"k": "ü"}


def test_the_file_format(path: Path) -> None:
    store = make(path)
    store.save("a", LAYOUT)
    store.set_default("a")
    assert json.loads(path.read_text(encoding="utf-8")) == {
        "version": 1,
        "default": "a",
        "layouts": {"a": {"layout": LAYOUT, "updated": 100.0}},
    }


def test_numeric_looking_names_stay_strings(path: Path) -> None:
    store = make(path)
    store.save("1", LAYOUT)
    assert make(path).get("1")["layout"] == LAYOUT


@pytest.mark.skipif(sys.platform == "win32", reason="file mode bits are POSIX only")
def test_the_file_is_owner_only(path: Path) -> None:
    store = make(path)
    store.save("a", LAYOUT)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_a_failed_replace_keeps_the_old_file_and_memory(
    path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = make(path)
    store.save("a", LAYOUT)
    before = path.read_bytes()

    def fail(*_args: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", fail)
    with pytest.raises(OSError, match="disk full"):
        store.save("b", LAYOUT)
    with pytest.raises(OSError, match="disk full"):
        store.delete("a")
    with pytest.raises(OSError, match="disk full"):
        store.set_default("a")
    assert path.read_bytes() == before
    assert [n["name"] for n in store.names()] == ["a"]
    assert store.default is None
    assert sorted(p.name for p in path.parent.iterdir()) == ["layouts.json"]


def test_a_failed_save_of_a_rename_rolls_back(path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = make(path)
    store.save("a", LAYOUT)
    store.set_default("a")

    def fail(*_args: Any) -> None:
        raise OSError("nope")

    monkeypatch.setattr(os, "replace", fail)
    with pytest.raises(OSError, match="nope"):
        store.rename("a", "b")
    assert store.default == "a"
    assert store.get("a")["layout"] == LAYOUT


@pytest.mark.parametrize(
    "content",
    [
        "not json",
        "[]",
        '{"version": 2, "layouts": {}}',
        '{"version": 1, "layouts": []}',
        '{"version": 1, "layouts": {"a": 1}}',
        '{"version": 1, "layouts": {"a": {"layout": [], "updated": 1}}}',
        '{"version": 1, "layouts": {"a": {"layout": {}, "updated": "x"}}}',
        '{"version": 1, "layouts": {"a": {"layout": {}, "updated": true}}}',
    ],
)
def test_a_corrupt_file_is_set_aside_and_the_store_starts_empty(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True)
    path.write_text(content, encoding="utf-8")
    store = make(path)
    assert store.names() == []
    assert not path.exists()
    assert path.with_name("layouts.json.corrupt").read_text(encoding="utf-8") == content
    store.save("a", LAYOUT)
    assert make(path).get("a")["layout"] == LAYOUT


def test_a_default_naming_no_layout_is_dropped(path: Path) -> None:
    path.parent.mkdir(parents=True)
    path.write_text(
        json.dumps(
            {
                "version": 1,
                "default": "gone",
                "layouts": {"a": {"layout": {}, "updated": 1}},
            }
        ),
        encoding="utf-8",
    )
    assert make(path).default is None


def test_check_name_accepts_good_names() -> None:
    for name in ("a", "My layout", "ü", "x" * MAX_NAME_LENGTH, "1"):
        assert check_name(name) == name


@pytest.mark.parametrize(
    "name", ["", " a", "a ", "x" * (MAX_NAME_LENGTH + 1), "a\nb", "a\x00", 5, None, ["a"]]
)
def test_check_name_refuses_bad_names(name: Any) -> None:
    with pytest.raises(LayoutError) as err:
        check_name(name)
    assert err.value.code == "bad_name"


@pytest.mark.parametrize(
    ("value", "depth"),
    [
        ({}, 1),
        ({"a": 1, "b": "x", "c": None}, 1),
        ({"a": {"b": []}}, 3),
        ({"a": [[1], 2]}, 3),
        ([[[]]], 3),
        (5, 0),
    ],
)
def test_layout_depth(value: Any, depth: int) -> None:
    assert layout_depth(value) == depth


def test_layout_depth_does_not_recurse() -> None:
    value: dict[str, Any] = {}
    node = value
    for _ in range(2999):
        node["a"] = {}
        node = node["a"]
    assert layout_depth(value) == 3000


def stored_layout_of_depth(depth: int) -> str:
    layout: dict[str, Any] = {}
    node = layout
    for _ in range(depth - 1):
        node["a"] = {}
        node = node["a"]
    return json.dumps({"version": 1, "layouts": {"a": {"layout": layout, "updated": 1}}})


def test_a_stored_layout_at_the_depth_limit_loads(path: Path) -> None:
    path.parent.mkdir(parents=True)
    path.write_text(stored_layout_of_depth(MAX_LAYOUT_DEPTH), encoding="utf-8")
    assert make(path).names()[0]["name"] == "a"
    assert path.exists()


def test_a_stored_layout_deeper_than_the_limit_is_set_aside(path: Path) -> None:
    content = stored_layout_of_depth(MAX_LAYOUT_DEPTH + 1)
    path.parent.mkdir(parents=True)
    path.write_text(content, encoding="utf-8")
    store = make(path)
    assert store.names() == []
    assert not path.exists()
    assert path.with_name("layouts.json.corrupt").read_text(encoding="utf-8") == content
