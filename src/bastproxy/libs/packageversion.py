# Project: bastproxy
# Filename: libs/packageversion.py
#
# File Description: work out the live version of the proxy and of plugin packages
#
# By: Bast
"""The live version of the proxy and of the plugin packages that run beside it.

``bastproxy._version`` (hatch-vcs) is written only when the package is installed or
synced, so in a git checkout it goes stale as commits land. For a package that runs from a
git checkout this module works out the version from git, in the PEP 440 form hatch-vcs
uses:

- ``X.Y.Z`` on a tag;
- ``X.Y.(Z+1).devN+g<hash>`` past one;
- ``.dYYYYMMDD`` added when a tracked file has uncommitted changes.

Anywhere else (an installed package, no ``git``, a failing command) the package's
``__version__`` is used. Only plain release tags are understood (an optional ``v`` or ``d``
prefix, then digits and dots); a different nearest tag falls back to ``__version__``.

Git runs with list arguments, never a shell, in the package's own directory, with a short
timeout, and at most once per package per process: results are cached by directory.

Classes:
    - None

Functions:
    - `format_version`: build the version string from the git facts.
    - `git_version`: the version of a package directory, from git.
    - `package_version`: `git_version` with a fallback, cached.
    - `proxy_version`: the version of the running proxy.
    - `package_entry` / `package_entries`: the records sent to web clients.
    - `clear_cache`: forget the cached versions.

"""

# Standard Library
import datetime
import logging
import os
import re
import shutil
import subprocess  # nosec B404  # git runs with list args, no shell, a short timeout
import sys
from collections.abc import Iterable
from pathlib import Path
from types import ModuleType

logger = logging.getLogger(__name__)

GIT_TIMEOUT = 2.0
"""Seconds a single git command may run."""

MAX_NAME_LENGTH = 100
MAX_VERSION_LENGTH = 100
MAX_URL_LENGTH = 300

_TAG_RE = re.compile(r"^[vd]?(\d+(?:\.\d+)*)$")
_SHA_RE = re.compile(r"^[0-9a-f]{7,64}$")
_GIT_ENV_DROP = (
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_INDEX_FILE",
    "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_COMMON_DIR",
    "GIT_NAMESPACE",
)

_cache: dict[Path, str | None] = {}


def clear_cache() -> None:
    """Forget every cached git version."""
    _cache.clear()


def _git_env() -> dict[str, str]:
    """The environment for git: the repository-selecting variables dropped, no optional locks."""
    env = {key: value for key, value in os.environ.items() if key not in _GIT_ENV_DROP}
    env["GIT_OPTIONAL_LOCKS"] = "0"
    return env


def _run_git(directory: Path, *args: str) -> str | None:
    """Run ``git`` in ``directory``.

    Args:
        directory: The working directory for the command.
        *args: The git arguments.

    Returns:
        The stripped standard output, or None when git is missing, the command fails or
        times out.

    """
    git = shutil.which("git")
    if git is None:
        return None
    try:
        result = subprocess.run(
            [git, *args],
            cwd=directory,
            env=_git_env(),
            capture_output=True,
            text=True,
            timeout=GIT_TIMEOUT,
            check=False,
            stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        logger.debug("git %s failed in %s: %s", args[0], directory, exc)
        return None
    if result.returncode != 0:
        return None
    return result.stdout.strip()


def _next_release(release: str) -> str:
    """The release after ``release``: its last number plus one."""
    parts = release.split(".")
    parts[-1] = str(int(parts[-1]) + 1)
    return ".".join(parts)


def format_version(
    tag: str | None, distance: int, sha: str, dirty: bool, today: datetime.date
) -> str | None:
    """Build the version string from what git reported.

    Args:
        tag: The nearest tag, or None when the repository has no tags (base ``0.0.0``).
        distance: The commits since the tag, or the commit count with no tag.
        sha: The full hash of ``HEAD``.
        dirty: True when a tracked file has uncommitted changes.
        today: The date for the dirty suffix.

    Returns:
        The version, or None when the tag is not a plain release tag.

    """
    if tag is None:
        release = "0.0.0"
    else:
        match = _TAG_RE.match(tag)
        if match is None:
            return None
        release = match.group(1)
        if distance == 0 and not dirty:
            return release
    version = f"{_next_release(release)}.dev{distance}+g{sha[:9]}"
    if dirty:
        version += f".d{today:%Y%m%d}"
    return version


def _parse_describe(output: str) -> tuple[str, int] | None:
    """Split ``tag-N-gSHA`` into the tag and N, or None when it does not fit."""
    parts = output.rsplit("-", 2)
    if len(parts) != 3 or not parts[1].isdigit() or not parts[2].startswith("g"):
        return None
    return parts[0], int(parts[1])


def git_version(directory: Path, today: datetime.date | None = None) -> str | None:
    """Work out a package directory's version from git.

    Args:
        directory: The package directory (the one holding ``__init__.py``).
        today: The date for the dirty suffix; the current UTC date when None.

    Returns:
        The version, or None when the directory is not a tracked package of a git checkout,
        git is missing or fails, or the nearest tag is not a plain release tag.

    """
    if _run_git(directory, "ls-files", "--error-unmatch", "--", "__init__.py") is None:
        return None
    sha = _run_git(directory, "rev-parse", "HEAD")
    if sha is None or _SHA_RE.match(sha) is None:
        return None

    tag: str | None
    described = _run_git(
        directory, "describe", "--tags", "--long", "--abbrev=40", "--match", "*[0-9]*"
    )
    if described is not None:
        parsed = _parse_describe(described)
        if parsed is None:
            return None
        tag, distance = parsed
    else:
        count = _run_git(directory, "rev-list", "--count", "HEAD")
        if count is None or not count.isdigit():
            return None
        tag, distance = None, int(count)

    status = _run_git(directory, "status", "--porcelain", "--untracked-files=no", "--", ".")
    if status is None:
        return None
    day = today if today is not None else datetime.datetime.now(datetime.UTC).date()
    return format_version(tag, distance, sha, bool(status), day)


def package_version(directory: Path, fallback: str, today: datetime.date | None = None) -> str:
    """The version of a package: from git when it runs from a checkout, else ``fallback``.

    Git runs once per directory; the result is cached.

    Args:
        directory: The package directory.
        fallback: The package's ``__version__``.
        today: The date for the dirty suffix; the current UTC date when None.

    Returns:
        The version string.

    """
    try:
        key = directory.resolve()
    except OSError:
        return fallback
    if key not in _cache:
        try:
            _cache[key] = git_version(key, today)
        except Exception:
            logger.exception("could not work out the version of %s from git", key)
            _cache[key] = None
    return _cache[key] or fallback


def proxy_version() -> str:
    """The version of the running proxy: from its git checkout, else ``bastproxy.__version__``."""
    import bastproxy

    return package_version(Path(bastproxy.__file__).parent, bastproxy.__version__)


def _clean_text(value: object, limit: int) -> str | None:
    """A non-empty printable string within ``limit`` characters, or None."""
    if not isinstance(value, str):
        return None
    text = value.strip()
    if not text or len(text) > limit or not text.isprintable():
        return None
    return text


def package_entry(name: str, module: ModuleType | None) -> dict[str, str] | None:
    """The ``{name, version, url?}`` record for one imported plugin package.

    Args:
        name: The top-level module name.
        module: The imported top-level module, or None when it is not imported.

    Returns:
        The record, or None when the module has no usable ``__version__`` string.
        ``__title__`` sets the name, ``__url__`` the url when it is an ``https`` link.

    """
    if module is None:
        return None
    declared = _clean_text(getattr(module, "__version__", None), MAX_VERSION_LENGTH)
    if declared is None:
        return None
    version = declared
    module_file = getattr(module, "__file__", None)
    if isinstance(module_file, str):
        live = package_version(Path(module_file).parent, declared)
        version = _clean_text(live, MAX_VERSION_LENGTH) or declared
    title = _clean_text(getattr(module, "__title__", None), MAX_NAME_LENGTH) or name
    entry = {"name": title, "version": version}
    url = _clean_text(getattr(module, "__url__", None), MAX_URL_LENGTH)
    if url is not None and url.lower().startswith("https://") and len(url) > len("https://"):
        entry["url"] = url
    return entry


def package_entries(names: Iterable[str]) -> list[dict[str, str]]:
    """The records for the named top-level packages, sorted by name.

    A package that is not imported, has no ``__version__`` or fails is left out.
    """
    entries: list[dict[str, str]] = []
    for name in names:
        try:
            entry = package_entry(name, sys.modules.get(name))
        except Exception:
            logger.exception("could not read the version of package %s", name)
            continue
        if entry is not None:
            entries.append(entry)
    return sorted(entries, key=lambda entry: entry["name"])
