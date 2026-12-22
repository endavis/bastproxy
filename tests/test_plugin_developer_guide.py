"""The plugin developer guide names only API names and imports that exist (#387).

``tests/plugins/test_api_names_exist.py`` scans ``src`` only, so it does not see the docs. This
test applies the same registration check to the guide, and imports every name the guide's Python
excerpts import, so a renamed decorator or record fails here instead of misleading a reader.
"""

from __future__ import annotations

import ast
import builtins
import importlib
import re
from pathlib import Path

import pytest

from bastproxy.plugins.core.utils.plugin._utils import CONVERTERS
from tests.plugins.test_api_names_exist import Site, _collect, _missing

GUIDE = Path(__file__).resolve().parents[1] / "docs" / "plugin-developer-guide.md"

API_NAME = re.compile(r"\b((?:plugins|libs)\.[\w.]+:[\w.{}]+)")
FENCE = re.compile(r"```python\n(.*?)```", re.DOTALL)
IMPORT_LINE = re.compile(r"^from (bastproxy[\w.]*) import ([\w, ]+)$", re.MULTILINE)


def _guide_api_names() -> dict[str, list[Site]]:
    names: dict[str, list[Site]] = {}
    for number, line in enumerate(GUIDE.read_text(encoding="utf-8").splitlines(), start=1):
        for match in API_NAME.finditer(line):
            name = match.group(1).rstrip(".")
            names.setdefault(name, []).append((GUIDE.name, number))
    return names


def _guide_imports() -> list[tuple[str, str]]:
    imports: list[tuple[str, str]] = []
    for fence in FENCE.findall(GUIDE.read_text(encoding="utf-8")):
        for module, names in IMPORT_LINE.findall(fence):
            imports.extend((module, name.strip()) for name in names.split(","))
    return imports


def test_every_api_name_in_the_guide_is_registered() -> None:
    names = _guide_api_names()
    assert len(names) >= 6
    _, registered, patterns, _ = _collect()
    missing = _missing(names, registered, patterns)
    assert not missing, f"API names in the guide that are not registered: {sorted(missing)}"


def test_every_name_the_guide_imports_exists() -> None:
    imports = _guide_imports()
    assert len(imports) >= 8
    for module, name in imports:
        assert hasattr(importlib.import_module(module), name), f"{module} has no {name}"


def test_a_name_that_does_not_exist_is_reported() -> None:
    _, registered, patterns, _ = _collect()
    fake: dict[str, list[Site]] = {"plugins.core.events:no.such": [(GUIDE.name, 1)]}
    assert set(_missing(fake, registered, patterns)) == set(fake)


def test_the_import_check_notices_a_missing_name() -> None:
    assert not hasattr(importlib.import_module("bastproxy.libs.records"), "NoSuchRecord")


@pytest.mark.parametrize("line", ["from bastproxy.libs.records import A, B"])
def test_import_pattern_matches_a_plain_import(line: str) -> None:
    assert IMPORT_LINE.findall(line) == [("bastproxy.libs.records", "A, B")]


# Settings examples (#1142). `setting.add` takes the type object (a key of CONVERTERS), or one of
# the names `value.verify` handles as strings; `"str"` is "unknown setting type".
# The event is `ev_{plugin_id}_var_{setting}_modified` with the dotted plugin id, so a plugin
# id with no dot, or an `ev_plugins_...` spelling, names an event nothing raises.
DOCS = GUIDE.parent
SETTING_DOCS = [GUIDE, *sorted((DOCS / "claude").glob("*.md"))]
STRING_TYPES = {"color", "miltime", "timelength"}
SETTING_ADD = re.compile(r"plugins\.core\.settings:setting\.add\"\)\(")
SETTING_EVENT = re.compile(r"\bev_([\w.{}<>]+?)_var_\w+_modified")
PLUGIN_ID_PLACEHOLDERS = {"{plugin_id}", "<plugin_id>"}


def _call_args(text: str, start: int) -> str:
    """Return the text between the parentheses that open just before ``start``."""
    depth = 1
    quote = ""
    for i in range(start, len(text)):
        char = text[i]
        if quote:
            if char == quote:
                quote = ""
        elif char in "\"'":
            quote = char
        elif char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if depth == 0:
                return text[start:i]
    raise AssertionError("unbalanced parentheses in a setting.add example")


def _bad_setting_types(text: str) -> list[str]:
    bad = []
    for match in SETTING_ADD.finditer(text):
        call = ast.parse("f(" + _call_args(text, match.end()) + ")", mode="eval").body
        assert isinstance(call, ast.Call)
        stype = call.args[3]
        if isinstance(stype, ast.Name):
            ok = getattr(builtins, stype.id, None) in CONVERTERS
        else:
            ok = isinstance(stype, ast.Constant) and stype.value in STRING_TYPES
        if not ok:
            bad.append(ast.unparse(stype))
    return bad


def _bad_setting_events(text: str) -> list[str]:
    return [
        match.group(0)
        for match in SETTING_EVENT.finditer(text)
        if "." not in match.group(1) and match.group(1) not in PLUGIN_ID_PLACEHOLDERS
    ]


@pytest.mark.parametrize("path", SETTING_DOCS, ids=lambda p: p.name)
def test_setting_add_examples_pass_a_type_object(path: Path) -> None:
    bad = _bad_setting_types(path.read_text(encoding="utf-8"))
    assert not bad, f"{path.name}: setting.add types that value.verify refuses: {bad}"


@pytest.mark.parametrize("path", SETTING_DOCS, ids=lambda p: p.name)
def test_changed_setting_events_use_the_dotted_plugin_id(path: Path) -> None:
    bad = _bad_setting_events(path.read_text(encoding="utf-8"))
    assert not bad, f"{path.name}: changed-setting event names with no dotted plugin id: {bad}"


def test_the_setting_checks_see_the_examples() -> None:
    adds = sum(len(SETTING_ADD.findall(p.read_text(encoding="utf-8"))) for p in SETTING_DOCS)
    events = sum(len(SETTING_EVENT.findall(p.read_text(encoding="utf-8"))) for p in SETTING_DOCS)
    assert adds >= 10
    assert events >= 5


def test_the_setting_checks_flag_the_old_spellings() -> None:
    old = 'self.api("plugins.core.settings:setting.add")(self.plugin_id, "n", "x", "str", "h (x)")'
    assert _bad_setting_types(old) == ["'str'"]
    assert _bad_setting_types(old.replace('"str"', "str")) == []
    assert _bad_setting_types(old.replace('"str"', '"timelength"')) == []
    for name in ("ev_myplugin_var_a_modified", "ev_plugins_myplugin_var_a_modified"):
        assert _bad_setting_events(name) == [name]
    for name in (
        "ev_{plugin_id}_var_a_modified",
        "ev_<plugin_id>_var_a_modified",
        "ev_plugins.core.triggers_var_a_modified",
    ):
        assert _bad_setting_events(name) == []
