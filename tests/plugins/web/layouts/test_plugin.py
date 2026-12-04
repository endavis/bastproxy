"""The layouts plugin: it opens its file and adds the six requests (#918)."""

from pathlib import Path
from types import SimpleNamespace
from typing import Any

from bastproxy.plugins.web.layouts.plugin._layouts import FILE_NAME, LayoutsPlugin


class _Stub:
    plugin_id = "plugins.web.layouts"
    store: Any

    def __init__(self, base: Path) -> None:
        self.plugin_info = SimpleNamespace(data_directory=base / "layouts")
        self.added: list[tuple[str, Any, bool]] = []

        def api(name: str) -> Any:
            assert name == "plugins.core.web:web.request.add"

            def add(owner: str, request: str, handler: Any, *, view_only: bool = False) -> str:
                assert owner == self.plugin_id
                assert callable(handler)
                self.added.append((request, handler, view_only))
                return f"web.layouts.{request}"

            return add

        self.api = api


def test_the_store_file_is_in_the_data_directory(tmp_path: Path) -> None:
    stub = _Stub(tmp_path)
    LayoutsPlugin._phook_init_plugin(stub)
    stub.store.save("a", {"k": 1})
    assert (tmp_path / "layouts" / FILE_NAME).is_file()
    assert FILE_NAME == "layouts.json"


def test_the_six_requests_are_added_and_only_list_and_load_allow_view_only(
    tmp_path: Path,
) -> None:
    stub = _Stub(tmp_path)
    LayoutsPlugin._phook_init_plugin(stub)
    LayoutsPlugin._phook_add_requests(stub)
    assert {name: view for name, _, view in stub.added} == {
        "list": True,
        "load": True,
        "save": False,
        "rename": False,
        "delete": False,
        "default": False,
    }
