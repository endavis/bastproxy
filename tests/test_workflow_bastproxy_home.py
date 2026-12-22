"""Every workflow job that imports bastproxy sets and creates BASTPROXY_HOME (#1140).

`import bastproxy` raises `RuntimeError` unless `BASTPROXY_HOME` names an existing
directory. The release and TestPyPI build jobs ran `import bastproxy` with neither,
and no run had caught it yet. A job whose steps import the package (`python -c` or
a heredoc with `import bastproxy`, the `bastproxy` console script, pytest, or a
doit task that runs the tests or the built wheel) sets `BASTPROXY_HOME` at workflow,
job or step level, and a step before the first import creates the directory.

Reads only `.github/`, so it ships downstream without depending on shed code.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import pytest
import yaml

WORKFLOWS = Path(__file__).resolve().parents[1] / ".github" / "workflows"
IMPORTS_BASTPROXY = re.compile(
    r"\bimport bastproxy\b"
    r"|\bfrom bastproxy\b"
    r"|\buv run (?:--[\w-]+ )*bastproxy\b"
    r"|\bpytest\b"
    r"|\bmutmut run\b"
    r"|\bdoit (?:--continue )?(?:code_check|code_test|code_coverage|package_wheel_check)\b"
)
HOME = "BASTPROXY_HOME"


def _imports(step: dict[str, Any]) -> bool:
    return bool(IMPORTS_BASTPROXY.search(str(step.get("run", ""))))


def _creates_home(step: dict[str, Any]) -> bool:
    run = str(step.get("run", ""))
    return "mkdir" in run and HOME in run


def jobs_missing_home(workflow: dict[Any, Any]) -> list[str]:
    """Return the ids of the jobs that import bastproxy without setting and creating the home."""
    workflow_env = workflow.get("env") or {}
    missing = []
    for job_id, job in (workflow.get("jobs") or {}).items():
        steps = job.get("steps") or []
        importing = [i for i, step in enumerate(steps) if _imports(step)]
        if not importing:
            continue
        job_env = job.get("env") or {}
        is_set = (
            HOME in workflow_env
            or HOME in job_env
            or all(HOME in (steps[i].get("env") or {}) for i in importing)
        )
        created = any(_creates_home(step) for step in steps[: importing[0]])
        if not (is_set and created):
            missing.append(job_id)
    return missing


def _workflows() -> list[tuple[str, dict[Any, Any]]]:
    return [
        (path.name, yaml.safe_load(path.read_text(encoding="utf-8")))
        for path in sorted(WORKFLOWS.glob("*.yml"))
    ]


WORKFLOW_DATA = _workflows()


def test_discovery_finds_the_importing_jobs() -> None:
    importing = {
        (name, job_id)
        for name, data in WORKFLOW_DATA
        for job_id, job in (data.get("jobs") or {}).items()
        if any(_imports(step) for step in job.get("steps") or [])
    }
    assert ("ci.yml", "test") in importing
    assert ("release.yml", "build") in importing
    assert ("testpypi.yml", "build") in importing


@pytest.mark.parametrize(("name", "data"), WORKFLOW_DATA, ids=[n for n, _ in WORKFLOW_DATA])
def test_importing_jobs_set_and_create_the_home(name: str, data: dict[Any, Any]) -> None:
    assert jobs_missing_home(data) == [], f"{name}: set and create {HOME} before importing"


_IMPORT = {"name": "Show", "run": "uv run python -c 'import bastproxy'"}
_MKDIR = {"name": "Create", "run": 'mkdir -p "$BASTPROXY_HOME"'}
_ENV = {HOME: "${{ github.workspace }}/tmp/bastproxy_home"}


@pytest.mark.parametrize(
    ("workflow", "expected"),
    [
        ({"jobs": {"j": {"steps": [_IMPORT]}}}, ["j"]),
        ({"jobs": {"j": {"env": _ENV, "steps": [_IMPORT]}}}, ["j"]),
        ({"jobs": {"j": {"steps": [_MKDIR, _IMPORT]}}}, ["j"]),
        ({"jobs": {"j": {"env": _ENV, "steps": [_IMPORT, _MKDIR]}}}, ["j"]),
        ({"jobs": {"j": {"steps": [{"run": "uv run pytest"}]}}}, ["j"]),
        ({"jobs": {"j": {"env": _ENV, "steps": [_MKDIR, _IMPORT]}}}, []),
        ({"env": _ENV, "jobs": {"j": {"steps": [_MKDIR, _IMPORT]}}}, []),
        ({"jobs": {"j": {"steps": [_MKDIR, {**_IMPORT, "env": _ENV}]}}}, []),
        ({"jobs": {"j": {"steps": [{"run": "echo hello"}]}}}, []),
        ({"jobs": {"j": {"uses": "./.github/workflows/ci.yml"}}}, []),
    ],
    ids=[
        "no-env-no-dir",
        "env-only",
        "dir-only",
        "dir-after-import",
        "pytest-without-either",
        "job-env-and-dir",
        "workflow-env-and-dir",
        "step-env-and-dir",
        "no-import",
        "reusable-workflow-job",
    ],
)
def test_checker_flags_a_job_without_the_home(
    workflow: dict[Any, Any], expected: list[str]
) -> None:
    assert jobs_missing_home(workflow) == expected
