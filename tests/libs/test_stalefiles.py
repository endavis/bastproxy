"""Tests for the changed-on-disk file snapshot (#1107)."""

import os
import types
from pathlib import Path

from bastproxy.libs.stalefiles import FileSnapshot


def make_module(name: str, path: Path | None, **attrs: object) -> types.ModuleType:
    module = types.ModuleType(name)
    if path is not None:
        module.__file__ = str(path)
    for key, value in attrs.items():
        setattr(module, key, value)
    return module


def write(path: Path, text: str = "x = 1\n") -> Path:
    path.write_text(text, encoding="utf-8")
    return path


def bump(path: Path, seconds: int) -> None:
    info = path.stat()
    os.utime(path, ns=(info.st_atime_ns, info.st_mtime_ns + seconds * 1_000_000_000))


def test_nothing_changed_gives_three_empty_groups(tmp_path: Path) -> None:
    mods = {"a": make_module("a", write(tmp_path / "a.py"))}
    snap = FileSnapshot()
    snap.record_modules(mods)
    assert snap.stale({}, mods) == {"restart": [], "reload": [], "client": []}


def test_newer_older_size_and_missing_are_listed(tmp_path: Path) -> None:
    newer = write(tmp_path / "newer.py")
    older = write(tmp_path / "older.py")
    sized = write(tmp_path / "sized.py")
    gone = write(tmp_path / "gone.py")
    mods = {p.stem: make_module(p.stem, p) for p in (newer, older, sized, gone)}
    snap = FileSnapshot()
    snap.record_modules(mods)
    bump(newer, 10)
    bump(older, -10)
    info = sized.stat()
    sized.write_text("x = 123456\n", encoding="utf-8")
    os.utime(sized, ns=(info.st_atime_ns, info.st_mtime_ns))
    gone.unlink()
    found = snap.stale({}, mods)["restart"]
    assert [(Path(f.path).name, f.reason) for f in found] == [
        ("gone.py", "missing"),
        ("newer.py", "changed"),
        ("older.py", "changed"),
        ("sized.py", "changed"),
    ]
    assert found[0].module == "gone"


def test_reloadable_module_goes_to_reload_group(tmp_path: Path) -> None:
    plug = write(tmp_path / "plug.py")
    core = write(tmp_path / "core.py")
    mods = {"plug": make_module("plug", plug), "core": make_module("core", core)}
    snap = FileSnapshot()
    snap.record_modules(mods)
    bump(plug, 5)
    bump(core, 5)
    found = snap.stale({"plug": "plugins.x.y"}, mods)
    assert [(f.module, f.plugin_id) for f in found["reload"]] == [("plug", "plugins.x.y")]
    assert [(f.module, f.plugin_id) for f in found["restart"]] == [("core", None)]


def test_unrecordable_modules_are_skipped(tmp_path: Path) -> None:
    builtin = make_module("b", tmp_path / "b.py")
    builtin.__spec__ = types.SimpleNamespace(origin="built-in")  # type: ignore[assignment]
    mods = {
        "nofile": make_module("nofile", None),
        "builtin": builtin,
        "absent": make_module("absent", tmp_path / "absent.py"),
        "none": None,
    }
    snap = FileSnapshot()
    snap.record_modules(mods)
    write(tmp_path / "absent.py")
    assert snap.stale({}, {}) == {"restart": [], "reload": [], "client": []}


def test_additive_versus_replace(tmp_path: Path) -> None:
    path = write(tmp_path / "m.py")
    mods = {"m": make_module("m", path)}
    snap = FileSnapshot()
    snap.record_modules(mods)
    bump(path, 5)
    snap.record_modules(mods)
    assert len(snap.stale({}, mods)["restart"]) == 1
    snap.record_modules(mods, replace=True)
    assert snap.stale({}, mods)["restart"] == []


def test_names_limits_recording(tmp_path: Path) -> None:
    one = write(tmp_path / "one.py")
    two = write(tmp_path / "two.py")
    mods = {"one": make_module("one", one), "two": make_module("two", two)}
    snap = FileSnapshot()
    snap.record_modules(mods, ["one"])
    bump(one, 5)
    bump(two, 5)
    # two was never recorded, so stale() records it now and does not list it
    assert [f.module for f in snap.stale({}, mods)["restart"]] == ["one"]


def test_forget_and_prune(tmp_path: Path) -> None:
    one = write(tmp_path / "one.py")
    two = write(tmp_path / "two.py")
    mods = {"one": make_module("one", one), "two": make_module("two", two)}
    snap = FileSnapshot()
    snap.record_modules(mods)
    snap.forget_modules(["one"])
    bump(one, 5)
    bump(two, 5)
    del mods["two"]
    # one was forgotten but is still imported, so it is recorded again at its new stamp
    assert snap.stale({}, mods) == {"restart": [], "reload": [], "client": []}


def test_data_files_by_group_and_forget(tmp_path: Path) -> None:
    schema = write(tmp_path / "s.json", "{}")
    index = write(tmp_path / "index.html", "<html>")
    snap = FileSnapshot()
    snap.record_data_file("schema", schema, "restart")
    snap.record_data_file("client", index, "client")
    snap.record_data_file("absent", tmp_path / "nope.json", "restart")
    bump(schema, 5)
    bump(index, 5)
    found = snap.stale({}, {})
    assert [Path(f.path).name for f in found["restart"]] == ["s.json"]
    assert [Path(f.path).name for f in found["client"]] == ["index.html"]
    assert found["client"][0].module is None
    snap.forget_data_file("client")
    assert snap.stale({}, {})["client"] == []
    index.unlink()
    snap.record_data_file("schema", schema, "restart")
    assert snap.stale({}, {})["restart"] == []
