# Project: bastproxy
# Filename: tests/conftest.py
#
# File Description: Pytest configuration and shared fixtures
#
# By: Bast
"""Pytest configuration and shared fixtures for bastproxy tests.

This module provides common fixtures and configuration for all tests in the
bastproxy test suite, plus the template's Hypothesis profiles and hermetic
subprocess/PATH guards.

"""

import asyncio
import os
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import click.globals
import pytest
from hypothesis import HealthCheck, settings

# Ensure src/ is on the import path so bastproxy.* imports resolve when running tests directly.
ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))


# CI profile: fewer examples, no deadline.
#
# `deadline=None` rather than a larger number (#736). These are property tests
# over string validation — they assert what a value *is*, never how long it took,
# and `benchmark.yml` covers timing separately. A wall-clock budget on a shared
# runner only adds a way for them to fail for reasons unrelated to the property.
#
# Windows runners were seen taking 1506ms on an example's first call and 0.01ms
# on the retry: interpreter and import warmup, not the code under test. The
# earlier 200ms -> 500ms relaxation did not survive that, and any finite
# replacement is a threshold a bad runner can still cross.
#
# Note that `suppress_health_check=[HealthCheck.too_slow]` does *not* cover this.
# The health check and the per-example deadline are separate mechanisms, which is
# why the profile looked protected against slow runners while still failing on
# them.
settings.register_profile(
    "ci",
    max_examples=50,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow, HealthCheck.differing_executors],
)

# Default profile: more thorough exploration for local development.
# Keeps Hypothesis's default deadline — a developer machine is not a shared
# runner, so a genuinely pathological slowdown is worth surfacing locally.
settings.register_profile(
    "default",
    max_examples=200,
    suppress_health_check=[HealthCheck.differing_executors],
)

settings.load_profile(os.environ.get("HYPOTHESIS_PROFILE", "default"))


# Mutation memory limit (#1553). A mutant can turn a loop into one that never ends
# and keeps allocating. mutmut limits a mutant's CPU time, not its memory, so one
# such mutant used up the memory of a CI runner and of a developer machine. The
# limit is set here, once per test process, because every mutant is tested in a
# process that loads this file, whichever process isolation mutmut uses. A mutant
# that hits the limit fails with MemoryError, which counts as killed.
MUTATION_MEMORY_LIMIT_ENV = "MUTATION_MEMORY_LIMIT_MB"
MUTATION_MEMORY_LIMIT_DEFAULT_MB = 2048


def _mutation_memory_limit_mb() -> int:
    """Return the limit in megabytes from the environment, 0 for no limit."""
    raw = os.environ.get(MUTATION_MEMORY_LIMIT_ENV, "").strip()
    if not raw:
        return MUTATION_MEMORY_LIMIT_DEFAULT_MB
    try:
        megabytes = int(raw)
    except ValueError:
        megabytes = -1
    if megabytes < 0:
        raise pytest.UsageError(
            f"{MUTATION_MEMORY_LIMIT_ENV}={raw!r} is not valid: use a whole number of "
            "megabytes, or 0 for no limit"
        )
    return megabytes


def _limit_memory() -> None:
    """Limit the address space of this process, never loosening a limit already set."""
    megabytes = _mutation_memory_limit_mb()
    try:
        import resource  # absent on Windows
    except ImportError:
        return
    if not megabytes:
        return
    limit = megabytes * 1024**2
    try:
        soft, hard = resource.getrlimit(resource.RLIMIT_AS)
        # The soft limit never exceeds the hard one, so a soft limit above `limit`
        # is the only case that needs lowering, and `limit` is then below the hard one.
        if soft == resource.RLIM_INFINITY or soft > limit:
            resource.setrlimit(resource.RLIMIT_AS, (limit, hard))
    except (ValueError, OSError):
        # macOS may refuse RLIMIT_AS. A run without the limit is the run as it was.
        return


# mutmut is in sys.modules in every process that tests a mutant, and in none of a
# plain pytest run: this file loads before any test can import it.
if "mutmut" in sys.modules:
    _limit_memory()


Spec = dict[str, Any] | BaseException | Callable[[list[str]], MagicMock | BaseException]


@pytest.fixture
def mock_subprocess() -> Iterator[MagicMock]:
    """Patch ``tools.doit.github.subprocess.run`` with a prefix-dispatch mock.

    Register command-prefix -> spec mappings via ``.register({...})``. Spec is one
    of: a dict of MagicMock kwargs (``stdout``/``stderr``/``returncode``,
    default ``returncode=0``), a ``BaseException`` instance to raise, or a
    callable ``(cmd) -> MagicMock | BaseException`` for prefix collisions where
    behavior depends on a later argument. Unknown prefixes raise ``AssertionError``.
    """
    with patch("tools.doit.github.subprocess.run") as mock_run:
        dispatch: dict[tuple[str, ...], Spec] = {}

        def side_effect(cmd: list[str], *_a: object, **_kw: object) -> MagicMock:
            for prefix, spec in dispatch.items():
                if tuple(cmd[: len(prefix)]) == prefix:
                    if isinstance(spec, BaseException):
                        raise spec
                    if callable(spec):
                        result = spec(cmd)
                        if isinstance(result, BaseException):
                            raise result
                        return result
                    return MagicMock(
                        returncode=spec.get("returncode", 0),
                        stdout=spec.get("stdout", ""),
                        stderr=spec.get("stderr", ""),
                    )
            raise AssertionError(f"unexpected cmd: {cmd}")

        mock_run.side_effect = side_effect
        mock_run.register = dispatch.update
        yield mock_run


# ---------------------------------------------------------------------------
# Hermetic PATH (#710)
# ---------------------------------------------------------------------------

# Unit tests were reaching the real `gh` binary 18 times per run — 14 of them
# `gh api user`, which is a *network* call. That makes results depend on whether
# the developer happens to be authenticated: #689 spent time diagnosing a 0.54pp
# coverage difference that turned out to be exactly this.
#
# Every test now runs with a stub `gh` ahead of the real one. It answers the
# handful of commands the code under test invokes with fixed output matching an
# unauthenticated CI runner, and exits 127 with a loud marker for anything else —
# so a new unmocked call fails visibly rather than depending on the machine.
#
# Tests needing specific `gh` behaviour prepend their own stub ahead of this one
# (see tests/test_statusline_gh_user.py::_stub_gh), which still works. Tests of
# Python code that shells out should mock `subprocess.run` instead; this fixture
# is the backstop for what slips through, and for shell scripts under test, which
# cannot be mocked at the Python level.
_GH_STUB_PY = """import sys

args = sys.argv[1:]
head = " ".join(args[:2])

if head == "auth status":
    # No token markers, so `_check_token_permissions` takes its else branch.
    # Both branches are pinned explicitly in test_setup_repo.py.
    print("Logged in to github.com as test-user", file=sys.stderr)
    sys.exit(0)

if head == "api user":
    # Unauthenticated: the statusline must render no user segment.
    print("gh: authentication required", file=sys.stderr)
    sys.exit(1)

if args[:1] == ["--version"]:
    print("gh version 0.0.0-stub (hermetic test stub)")
    sys.exit(0)

print(
    "HERMETIC-STUB: unmocked 'gh " + " ".join(args) + "' reached the real PATH (#710)",
    file=sys.stderr,
)
sys.exit(127)
"""


# Commands no test may reach through Python's subprocess. The PATH stub above
# covers shell scripts under test, but it cannot help on Windows: CreateProcess
# searches only `gh` and `gh.exe` and never consults PATHEXT for `.CMD`, so a
# Python-level `subprocess.run(["gh", ...])` would still find the real binary
# there. Failing the call outright makes hermeticity hold on every platform
# rather than on POSIX only (#710).
#
# Only `gh` is covered. `git` is invoked against tmp_path repositories where
# running the real binary is the point of the test, not a leak.
_UNMOCKED_COMMANDS = frozenset({"gh"})


@pytest.fixture(autouse=True)
def _no_unmocked_subprocess(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail loudly if a test shells out to `gh` without mocking it."""
    real_run = subprocess.run

    def guarded(cmd: object, *args: object, **kwargs: object) -> object:
        if isinstance(cmd, (list, tuple)) and cmd and str(cmd[0]) in _UNMOCKED_COMMANDS:
            raise AssertionError(
                f"unmocked subprocess call to {list(cmd)!r}. Patch subprocess.run in "
                "the module under test — a real call makes the result depend on the "
                "developer's machine (#710)."
            )
        # Deliberately signature-agnostic: this forwards arbitrary calls, so it
        # cannot match subprocess.run's overload set.
        return real_run(cmd, *args, **kwargs)  # type: ignore[call-overload]

    monkeypatch.setattr(subprocess, "run", guarded)


@pytest.fixture(autouse=True)
def _isolated_click_context() -> Iterator[None]:
    """Give each test an empty click context stack, and restore the previous one.

    mutmut 3.10 runs its stats pass inside its own ``run`` click command, so
    ``click.get_current_context(silent=True)`` returns mutmut's context instead of
    ``None``. A test that writes ``ctx.meta`` or pushes a context then leaks into
    later tests, and only under mutmut (#1387).

    click has no public API to clear the stack; ``click.globals._local.stack`` is
    the private list it lives in. ``_local`` is read directly, so a click release
    that renames it raises ``AttributeError`` here rather than silently isolating
    nothing; ``tests/test_conftest_click_isolation.py`` also asserts it exists.
    """
    local = click.globals._local
    had_stack = hasattr(local, "stack")
    original = getattr(local, "stack", None)
    local.stack = []
    try:
        yield
    finally:
        if had_stack:
            local.stack = original
        else:
            del local.stack


@pytest.fixture(autouse=True)
def _hermetic_path(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Put a stub `gh` ahead of the real one for every test.

    The dispatch lives in Python so there is one implementation; only the
    launcher differs per platform. Windows resolves executables through
    ``PATHEXT``, so an extensionless shell script named ``gh`` is not executable
    there — the first version of this fixture silently no-opped on Windows and
    the suite kept calling the real binary.

    Both launchers are written on Windows: ``gh.CMD`` for ``PATHEXT`` resolution,
    and an extensionless ``gh`` for the Git Bash used to run the shell scripts
    under test, which does not consult ``PATHEXT``.
    """
    bin_dir = tmp_path_factory.mktemp("hermetic-bin")
    (bin_dir / "_gh_stub.py").write_text(_GH_STUB_PY, encoding="utf-8")

    shim = bin_dir / "gh"
    shim.write_text(
        f'#!/bin/sh\nexec "{sys.executable}" "$(dirname "$0")/_gh_stub.py" "$@"\n',
        encoding="utf-8",
    )
    shim.chmod(0o755)

    if os.name == "nt":
        (bin_dir / "gh.CMD").write_text(
            f'@echo off\r\n"{sys.executable}" "%~dp0_gh_stub.py" %*\r\n',
            encoding="utf-8",
        )

    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")


@pytest.fixture(autouse=True)
def _isolated_git_config(
    tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Make every git subprocess ignore the developer's global and system config.

    A developer's ``tag.gpgsign`` / ``commit.gpgsign`` / hooks would otherwise
    make tests that run real ``git commit`` or ``git tag`` in ``tmp_path``
    repositories depend on the machine (#1292).
    """
    config = tmp_path_factory.mktemp("git-config") / "gitconfig"
    config.write_text("", encoding="utf-8")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")


@pytest.fixture(autouse=True)
def _no_git_package_versions(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Make package version lookups skip git, so a version is the package's ``__version__``.

    A real git lookup would make the proxy version depend on the checkout the tests run
    in. Tests of the git path restore ``_run_git`` with the ``real_git`` fixture (#970).
    """
    from bastproxy.libs import packageversion

    monkeypatch.setattr(packageversion, "_run_git", lambda directory, *args: None)
    packageversion.clear_cache()
    yield
    packageversion.clear_cache()


# ---------------------------------------------------------------------------
# bastproxy fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def temp_data_dir():
    """Create a temporary data directory for tests.

    Returns:
        Path: Path to temporary directory that is cleaned up after test.

    """
    temp_dir = Path(tempfile.mkdtemp())
    yield temp_dir
    shutil.rmtree(temp_dir, ignore_errors=True)


@pytest.fixture
def event_loop():
    """Create an event loop for async tests.

    Returns:
        asyncio.AbstractEventLoop: Event loop for async test execution.

    """
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    yield loop
    loop.close()


@pytest.fixture
def mock_api():
    """Create a mock API instance for testing.

    Returns:
        Mock API instance with common methods stubbed.

    """
    from unittest.mock import MagicMock

    from bastproxy.libs.api import API

    mock = MagicMock(spec=API)
    mock.owner_id = "test_owner"
    return mock
