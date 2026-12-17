"""Tests for the changed-files info line, command and API of the proxy plugin (#1107)."""

import types
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

from bastproxy.libs import stalefiles
from bastproxy.plugins.core.proxy.plugin import _proxy
from bastproxy.plugins.core.proxy.plugin._proxy import ProxyPlugin

EMPTY: dict[str, list[stalefiles.StaleFile]] = {"restart": [], "reload": [], "client": []}


def make_stub(tmp_path: Path, clientdir: str | None = None) -> MagicMock:
    stub = MagicMock()
    stub.plugin_id = "plugins.core.proxy"
    stub.api.BASEHOMEPATH = tmp_path
    stub.file_snapshot = stalefiles.FileSnapshot()
    stub.client_index_path = None
    stub.stale = EMPTY
    stub.clientdir = clientdir
    stub.instances = {}
    stub.infos = {}

    def api(name: str) -> Any:
        if name == "plugins.core.settings:setting.get":
            return lambda plugin_id, setting: stub.clientdir
        if name == "plugins.core.commands:command.format":
            return lambda plugin_id, command: f"#bp.core.proxy.{command}"
        if name == "plugins.core.commands:output.header.format":
            return lambda title: [f"== {title}"]
        if name == "plugins.core.proxy:file.stale.list":
            return lambda: stub.stale
        if name == "libs.plugins.loader:plugin.list.loaded":
            return lambda: list(stub.instances)
        if name == "libs.plugins.loader:plugin.instance.get":
            return lambda pid: stub.instances[pid]
        if name == "libs.plugins.loader:plugin.info.get":
            return lambda pid: stub.infos[pid]
        if name == "plugins.core.events:event.current.record.get":
            return lambda: stub.record
        return MagicMock()

    stub.api.side_effect = api
    stub._stale_files_text.side_effect = lambda: ProxyPlugin._stale_files_text(stub)
    stub._sync_client_file.side_effect = lambda: ProxyPlugin._sync_client_file(stub)
    stub._reloadable_modules.side_effect = lambda: ProxyPlugin._reloadable_modules(stub)
    stub._record_plugin_modules.side_effect = lambda pid: ProxyPlugin._record_plugin_modules(
        stub, pid
    )
    return stub


def item(path: str, group: str, plugin_id: str | None = None) -> stalefiles.StaleFile:
    return stalefiles.StaleFile(path, group, "changed", None, plugin_id)


def test_info_text_none_and_count(tmp_path: Path) -> None:
    stub = make_stub(tmp_path)
    assert ProxyPlugin._stale_files_text(stub) == "none"
    stub.stale = {**EMPTY, "restart": [item("a", "restart")], "client": [item("b", "client")]}
    assert ProxyPlugin._stale_files_text(stub) == (
        "2 file(s) changed on disk since start (see #bp.core.proxy.stale)"
    )


def test_command_lists_groups(tmp_path: Path) -> None:
    stub = make_stub(tmp_path)
    result = ProxyPlugin._command_stale(stub)
    assert result.success is True
    assert result.message == ["No files changed on disk since the proxy loaded them"]
    stub.stale = {
        "restart": [item("/r.py", "restart")],
        "reload": [item("/p.py", "reload", "plugins.x.y")],
        "client": [],
    }
    text = "\n".join(ProxyPlugin._command_stale(stub).message)
    assert "/p.py (changed) [plugins.x.y]" in text
    assert "/r.py (changed)" in text
    assert text.index("Picked up by reloading") < text.index("Need a proxy restart")


def test_api_uses_reloadable_modules_and_real_snapshot(tmp_path: Path) -> None:
    stub = make_stub(tmp_path)
    stub._reloadable_modules.side_effect = None
    stub._reloadable_modules.return_value = {}
    result = ProxyPlugin._api_file_stale_list(stub)
    assert set(result) == {"restart", "reload", "client"}


def add_plugin(stub: MagicMock, pid: str, location: str, can_reload: bool) -> None:
    stub.instances[pid] = types.SimpleNamespace(can_reload_f=can_reload)
    stub.infos[pid] = types.SimpleNamespace(package_import_location=location)


def test_reloadable_modules_rules(tmp_path: Path, monkeypatch: Any) -> None:
    stub = make_stub(tmp_path)
    add_plugin(stub, "p.one", "fake1", True)
    add_plugin(stub, "p.two", "fake2", False)
    mods = {
        "fake1": types.ModuleType("fake1"),
        "fake1.sub": types.ModuleType("fake1.sub"),
        "fake1.keep": types.ModuleType("fake1.keep"),
        "fake2": types.ModuleType("fake2"),
    }
    mods["fake1.keep"].CANRELOAD = False  # type: ignore[attr-defined]
    for name, module in mods.items():
        monkeypatch.setitem(__import__("sys").modules, name, module)
    assert ProxyPlugin._reloadable_modules(stub) == {"fake1": "p.one", "fake1.sub": "p.one"}


def test_plugin_loaded_replaces_and_unloaded_forgets(tmp_path: Path, monkeypatch: Any) -> None:
    stub = make_stub(tmp_path)
    add_plugin(stub, "p.one", "fake3", True)
    reload_file = tmp_path / "r.py"
    keep_file = tmp_path / "k.py"
    reload_file.write_text("a = 1\n", encoding="utf-8")
    keep_file.write_text("b = 1\n", encoding="utf-8")
    pkg = types.ModuleType("fake3")
    pkg.__file__ = str(reload_file)
    kept = types.ModuleType("fake3.keep")
    kept.__file__ = str(keep_file)
    kept.CANRELOAD = False  # type: ignore[attr-defined]
    sys_modules = __import__("sys").modules
    monkeypatch.setitem(sys_modules, "fake3", pkg)
    monkeypatch.setitem(sys_modules, "fake3.keep", kept)

    mods = {"fake3": pkg, "fake3.keep": kept}
    stub.file_snapshot.record_modules(mods)
    stub.record = {"plugin_id": "p.one"}
    reload_file.write_text("a = 22\n", encoding="utf-8")
    keep_file.write_text("b = 222\n", encoding="utf-8")
    # a plugin load records its reloadable modules again, at their new stamp
    ProxyPlugin._eventcb_stale_plugin_loaded(stub)
    assert [f.module for f in stub.file_snapshot.stale({}, mods)["restart"]] == ["fake3.keep"]
    reload_file.write_text("a = 3333\n", encoding="utf-8")
    keep_file.write_text("b = 33333\n", encoding="utf-8")
    # an unload forgets the reloadable module only; the CANRELOAD = False one stays tracked
    ProxyPlugin._eventcb_stale_plugin_unloaded(stub)
    assert [f.module for f in stub.file_snapshot.stale({}, mods)["restart"]] == ["fake3.keep"]


def test_client_file_follows_clientdir(tmp_path: Path) -> None:
    stub = make_stub(tmp_path, clientdir="web")
    (tmp_path / "web").mkdir()
    index = tmp_path / "web" / "index.html"
    index.write_text("<html>", encoding="utf-8")
    ProxyPlugin._record_data_files(stub)
    assert stub.client_index_path == index
    found = stub.file_snapshot.stale({}, {})
    assert found["client"] == []
    index.write_text("<html>changed</html>", encoding="utf-8")
    assert [f.path for f in stub.file_snapshot.stale({}, {})["client"]] == [str(index)]
    stub.clientdir = None
    ProxyPlugin._sync_client_file(stub)
    assert stub.client_index_path is None
    assert stub.file_snapshot.stale({}, {})["client"] == []


def test_schemas_recorded_as_restart(tmp_path: Path) -> None:
    stub = make_stub(tmp_path)
    ProxyPlugin._record_data_files(stub)
    schema = stalefiles.PACKAGE_ROOT / "plugins" / "core" / "web" / "schema"
    assert (schema / "socket-v1.schema.json").is_file()
    assert (schema / "view-v1.schema.json").is_file()
    assert stub.client_index_path is None
    assert _proxy.stalefiles is stalefiles
