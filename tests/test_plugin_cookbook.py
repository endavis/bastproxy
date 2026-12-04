"""The plugin cookbook page stays in step with the code it shows (#935).

Every python block on ``docs/plugin-cookbook.md`` is a copy of code in the test plugin
``plugins.test.cookbook``. Leading ``from``/``import`` lines of a block must each appear in the
source; the rest must appear there line for line, ignoring indentation.
"""

from __future__ import annotations

import importlib
import re
from pathlib import Path

from tests.plugins.test_api_names_exist import Site, _collect, _missing
from tests.test_plugin_developer_guide import API_NAME, FENCE, IMPORT_LINE

ROOT = Path(__file__).resolve().parents[1]
PAGE = ROOT / "docs" / "plugin-cookbook.md"
SOURCE = ROOT / "src" / "bastproxy" / "plugins" / "test" / "cookbook" / "plugin" / "_cookbook.py"
HEADING = re.compile(r"^## (I want to .+)$", re.MULTILINE)
EXPECTED_SECTIONS = 14


def _norm(text: str) -> str:
    return "\n".join(line.strip() for line in text.splitlines())


def _split(block: str) -> tuple[list[tuple[str, str]], str]:
    lines = block.strip("\n").splitlines()
    imports: list[tuple[str, str]] = []
    while lines and (not lines[0].strip() or lines[0].startswith(("from ", "import "))):
        if lines[0].strip():
            imports.extend(IMPORT_LINE.findall(lines[0].strip()))
        lines.pop(0)
    return imports, _norm("\n".join(lines)).strip("\n")


def _unmatched(blocks: list[str], source: str) -> list[str]:
    source_imports = [
        (m.group(1), {n.strip() for n in m.group(2).split(",")})
        for m in IMPORT_LINE.finditer(source)
    ]
    normalized = _norm(source)
    bad: list[str] = []
    for block in blocks:
        imports, rest = _split(block)
        wanted = [(m, {n.strip() for n in names.split(",")}) for m, names in imports]
        covered = all(
            any(module == m and names <= have for m, have in source_imports)
            for module, names in wanted
        )
        if not covered or rest not in normalized:
            bad.append(block)
    return bad


def _sections() -> dict[str, str]:
    text = PAGE.read_text(encoding="utf-8")
    parts = HEADING.split(text)
    return dict(zip(parts[1::2], parts[2::2], strict=True))


def test_the_page_has_the_expected_sections() -> None:
    assert len(_sections()) == EXPECTED_SECTIONS


def test_every_section_has_a_python_block_and_a_details_link() -> None:
    for title, body in _sections().items():
        assert FENCE.search(body), f"{title} has no python block"
        details = body[body.index("Details:") :] if "Details:" in body else ""
        assert "](" in details, f"{title} has no Details link"


def test_every_block_is_found_in_the_plugin_source() -> None:
    blocks = FENCE.findall(PAGE.read_text(encoding="utf-8"))
    assert len(blocks) >= EXPECTED_SECTIONS
    assert _unmatched(blocks, SOURCE.read_text(encoding="utf-8")) == []


def test_a_block_that_differs_from_the_source_is_reported() -> None:
    source = SOURCE.read_text(encoding="utf-8")
    assert _unmatched(["def _read_hp(self) -> int:\n    return 1\n"], source)
    assert _unmatched(["from bastproxy.libs.nothing import Missing\n\nx = 1\n"], source)


def test_every_api_name_on_the_page_is_registered() -> None:
    names: dict[str, list[Site]] = {}
    for number, line in enumerate(PAGE.read_text(encoding="utf-8").splitlines(), start=1):
        for match in API_NAME.finditer(line):
            names.setdefault(match.group(1).rstrip("."), []).append((PAGE.name, number))
    assert len(names) >= 10
    _, registered, patterns, _ = _collect()
    assert not _missing(names, registered, patterns)


def test_every_name_the_page_imports_exists() -> None:
    found = [
        (module, name.strip())
        for fence in FENCE.findall(PAGE.read_text(encoding="utf-8"))
        for module, names in IMPORT_LINE.findall(fence)
        for name in names.split(",")
    ]
    assert len(found) >= 8
    for module, name in found:
        assert hasattr(importlib.import_module(module), name), f"{module} has no {name}"
