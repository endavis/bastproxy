"""The private names the code reaches into in telnetlib3 and pydatatracker still exist (#1141).

Both dependencies are capped at their next breaking release in ``pyproject.toml`` and kept out of
automatic merges, but a release inside the cap can still rename a private name. A rename fails
here instead of at the first connection.

The telnetlib3 names come from the source: for each class that subclasses a telnetlib3 class,
every ``self._x`` and ``super()._x`` it uses and does not bind itself must exist on a real
instance. The names a class binds itself while telnetlib3 owns the same name are listed in
``SHADOWED``, because the class's own binding hides them from that scan.
"""

import ast
import importlib
import inspect
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
import telnetlib3
import telnetlib3.stream_writer

from bastproxy.libs.net.mud import MudTelnetClient, MudTelnetReader
from bastproxy.libs.net.negotiation import RecordingTelnetWriter
from bastproxy.libs.net.server import CustomTelnetServer

SRC = Path(__file__).parent.parent / "src" / "bastproxy"
NET = SRC / "libs" / "net"


def _encoding(**_kwargs: Any) -> str:
    return "utf8"


def _writer(**kwargs: Any) -> RecordingTelnetWriter:
    return RecordingTelnetWriter(MagicMock(), MagicMock(), fn_encoding=_encoding, **kwargs)


#: (source file, class name, factory for a real instance)
CLASSES: list[tuple[str, str, Callable[[], object]]] = [
    ("server.py", "CustomTelnetServer", CustomTelnetServer),
    ("mud.py", "MudTelnetReader", lambda: MudTelnetReader(fn_encoding=_encoding)),
    ("mud.py", "MudTelnetClient", MudTelnetClient),
    ("negotiation.py", "RecordingTelnetWriter", lambda: _writer(server=True)),
]

#: Names a class binds itself that telnetlib3 also owns, with the telnetlib3 base to check.
SHADOWED: dict[str, tuple[Callable[[], object], tuple[str, ...]]] = {
    "CustomTelnetServer": (telnetlib3.TelnetServer, ("_mccp2_enabled",)),
    "MudTelnetClient": (
        telnetlib3.TelnetClient,
        ("_reader_factory_encoding", "_writer_factory_encoding"),
    ),
    "RecordingTelnetWriter": (
        lambda: telnetlib3.TelnetWriterUnicode(
            MagicMock(), MagicMock(), fn_encoding=_encoding, server=True
        ),
        ("_handle_sb_gmcp", "_handle_sb_msdp", "_handle_sb_mssp", "_handle_sb_mccp3"),
    ),
}


def _is_private(name: str) -> bool:
    return name.startswith("_") and not name.startswith("__")


def _class_node(filename: str, class_name: str) -> ast.ClassDef:
    tree = ast.parse((NET / filename).read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef) and node.name == class_name:
            return node
    raise AssertionError(f"{class_name} not found in {filename}")


def _is_self_or_super(value: ast.expr) -> bool:
    if isinstance(value, ast.Name):
        return value.id == "self"
    return (
        isinstance(value, ast.Call)
        and isinstance(value.func, ast.Name)
        and value.func.id == "super"
    )


def _used_private_names(node: ast.ClassDef) -> set[str]:
    return {
        n.attr
        for n in ast.walk(node)
        if isinstance(n, ast.Attribute) and _is_self_or_super(n.value) and _is_private(n.attr)
    }


def _bound_private_names(node: ast.ClassDef) -> set[str]:
    """Names the class defines: methods, class-level bindings and ``__init__`` assignments."""
    bound: set[str] = set()
    for item in node.body:
        if isinstance(item, ast.FunctionDef | ast.AsyncFunctionDef):
            bound.add(item.name)
            if item.name == "__init__":
                for n in ast.walk(item):
                    if (
                        isinstance(n, ast.Attribute)
                        and isinstance(n.ctx, ast.Store)
                        and isinstance(n.value, ast.Name)
                        and n.value.id == "self"
                    ):
                        bound.add(n.attr)
        elif isinstance(item, ast.Assign):
            bound.update(t.id for t in item.targets if isinstance(t, ast.Name))
        elif isinstance(item, ast.AnnAssign) and isinstance(item.target, ast.Name):
            bound.add(item.target.id)
    return {name for name in bound if _is_private(name)}


@pytest.mark.asyncio  # the classes take the running event loop when they are made
@pytest.mark.parametrize(("filename", "class_name", "factory"), CLASSES)
async def test_inherited_private_telnetlib3_names_exist(
    filename: str, class_name: str, factory: Callable[[], object]
) -> None:
    node = _class_node(filename, class_name)
    inherited = _used_private_names(node) - _bound_private_names(node)
    instance = factory()
    missing = sorted(name for name in inherited if not hasattr(instance, name))
    assert not missing, f"{class_name} uses private names telnetlib3 no longer has: {missing}"


@pytest.mark.asyncio  # the classes take the running event loop when they are made
@pytest.mark.parametrize(("class_name", "spec"), list(SHADOWED.items()))
async def test_shadowed_private_telnetlib3_names_exist(
    class_name: str, spec: tuple[Callable[[], object], tuple[str, ...]]
) -> None:
    make_base, names = spec
    base = make_base()
    filename = next(f for f, c, _ in CLASSES if c == class_name)
    bound = _bound_private_names(_class_node(filename, class_name))
    stale = sorted(set(names) - bound)
    assert not stale, f"{class_name} no longer binds {stale}; update SHADOWED"
    missing = sorted(name for name in names if not hasattr(base, name))
    assert not missing, f"{type(base).__name__} no longer has {missing}"


def test_writer_still_counts_bytes_for_a_protocol_with_tx_bytes() -> None:
    """``MudTelnetClient._tx_bytes`` exists because the writer checks ``hasattr`` for it."""
    assert "_tx_bytes" in _bound_private_names(_class_node("mud.py", "MudTelnetClient"))
    assert 'hasattr(self._protocol, "_tx_bytes")' in inspect.getsource(telnetlib3.stream_writer)


def test_pydatatracker_names_imported_by_the_source_exist() -> None:
    found: list[tuple[str, str]] = []
    for path in SRC.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ImportFrom) and (node.module or "").split(".")[0] == (
                "pydatatracker"
            ):
                found.extend((node.module or "", alias.name) for alias in node.names)
    assert ("pydatatracker.types.actor", "current_actor") in found
    assert ("pydatatracker.utils.changelog", "ChangeLogEntry") in found
    for module_name, name in found:
        module = importlib.import_module(module_name)
        assert hasattr(module, name), f"{module_name} no longer has {name}"
