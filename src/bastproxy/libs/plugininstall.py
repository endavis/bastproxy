# Project: bastproxy
# Filename: libs/plugininstall.py
#
# File Description: install plugin packages from source (the bastproxy plugin command)
#
# By: Bast
"""Install plugin packages from source: ``bastproxy plugin install|update|list|remove``.

A plugin package kept in its own git repository is cloned under
``$BASTPROXY_HOME/plugins/.sources/<repo>/`` and its package folder is linked (or copied) as
``$BASTPROXY_HOME/plugins/<name>/``. ``plugins/.sources/installs.json`` records what was
installed (ADR-0031).

This module runs from a shell, outside the proxy. It takes the home folder as an argument
everywhere and uses no proxy API and no plugin; the only proxy module it uses is
``packageversion`` for ``list``. It uses the standard library only.

Git runs with list arguments, never a shell, with ``GIT_TERMINAL_PROMPT=0`` and
``GIT_ALLOW_PROTOCOL=file:https:ssh``.

Classes:
    - `PluginInstallError`: a refused or failed operation, with a message for the user.

Functions:
    - `install` / `update` / `remove` / `list_installed`: the four operations.
    - `find_package`: find the package folder of a cloned repo from its metadata.
    - `run_cli`: parse the arguments after ``bastproxy plugin`` and run them.

"""

# Standard Library
import argparse
import contextlib
import datetime
import importlib.metadata
import json
import keyword
import os
import re
import shutil
import stat
import subprocess  # nosec B404  # git runs with list args, no shell
import sys
import tempfile
import tomllib
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from bastproxy.libs import packageversion

SOURCES_DIRNAME = ".sources"
INSTALLS_FILENAME = "installs.json"
REPLACED_DIRNAME = "replaced"
ENTRY_POINT_GROUP = "bastproxy.plugins"
GIT_TIMEOUT = 600.0
"""Seconds a single git command (a clone, a fetch) may run."""

_REPO_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_REF_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/@+-]*$")
_SCP_RE = re.compile(r"^[A-Za-z0-9._-]+[@][A-Za-z0-9._-]+:[A-Za-z0-9._/~+-]+$")
_URL_RE = re.compile(r"^(https|ssh)://[^\s/@]+(?:[@][^\s/@]+)?(:\d+)?/[^\s]+$")
_MODULE_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_REQ_RE = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)\s*(?:\[[^\]]*\])?\s*(.*)$")
_SPEC_RE = re.compile(r"^(===|==|~=|!=|>=|<=|>|<)\s*([A-Za-z0-9.*+!_-]+)$")
_RELEASE_RE = re.compile(r"^\d+(?:\.\d+)*")
_VERSION_ASSIGN_RE = re.compile(r"""^__version__\s*=\s*['"]([^'"]+)['"]""", re.MULTILINE)
_GIT_ENV_DROP = (
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_INDEX_FILE",
    "GIT_OBJECT_DIRECTORY",
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_COMMON_DIR",
    "GIT_NAMESPACE",
)
_MODES = ("link", "copy")


class PluginInstallError(Exception):
    """A refused or failed plugin install operation; the message is shown to the user."""


# ---------------------------------------------------------------------------
# git
# ---------------------------------------------------------------------------


def _git_env() -> dict[str, str]:
    """The environment for git: no repository-selecting variables, no prompts, safe transports."""
    env = {key: value for key, value in os.environ.items() if key not in _GIT_ENV_DROP}
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GIT_ALLOW_PROTOCOL"] = "file:https:ssh"
    return env


def _run_git(cwd: Path, *args: str, check: bool = True) -> str:
    """Run ``git`` in ``cwd`` and return its stripped standard output.

    Args:
        cwd: The working directory.
        *args: The git arguments.
        check: Raise on a failing command; when False, return "" instead.

    Returns:
        The stripped standard output.

    Raises:
        PluginInstallError: git is missing, the command fails or times out (when ``check``).

    """
    git = shutil.which("git")
    if git is None:
        msg = "git is not installed or not on PATH"
        raise PluginInstallError(msg)
    try:
        result = subprocess.run(  # list args, no shell, fixed executable
            [git, *args],
            cwd=cwd,
            env=_git_env(),
            capture_output=True,
            text=True,
            timeout=GIT_TIMEOUT,
            check=False,
            stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        if not check:
            return ""
        msg = f"git {args[0]} failed: {exc}"
        raise PluginInstallError(msg) from exc
    if result.returncode != 0:
        if not check:
            return ""
        detail = result.stderr.strip() or result.stdout.strip() or f"exit {result.returncode}"
        msg = f"git {args[0]} failed: {detail}"
        raise PluginInstallError(msg)
    return result.stdout.strip()


def _git_ok(cwd: Path, *args: str) -> bool:
    """True when the git command succeeds."""
    try:
        _run_git(cwd, *args)
    except PluginInstallError:
        return False
    return True


# ---------------------------------------------------------------------------
# validation
# ---------------------------------------------------------------------------


def validate_source(source: str) -> str:
    """Check a source and return it in the form git is given.

    A source is an ``https://`` or ``ssh://`` URL, an scp-style ``user@host:path`` or an
    existing local directory (returned as an absolute path).

    Raises:
        PluginInstallError: the source is not one of those, or starts with ``-``.

    """
    source = source.strip()
    if not source or source.startswith("-"):
        msg = f"not a valid source: {source!r}"
        raise PluginInstallError(msg)
    if _URL_RE.match(source) or _SCP_RE.match(source):
        return source
    path = Path(source).expanduser()
    if path.is_dir():
        return str(path.resolve())
    msg = (
        f"not a valid source: {source!r} "
        "(use an https:// or ssh:// URL, user@host:path, or an existing local folder)"
    )
    raise PluginInstallError(msg)


def repo_name(source: str) -> str:
    """The folder name for a source's clone: its last path segment without ``.git``."""
    text = source.rstrip("/\\")
    last = re.split(r"[/\\:]", text)[-1]
    name = last.removesuffix(".git")
    if not _REPO_NAME_RE.match(name) or ".." in name:
        msg = f"cannot make a repo folder name from {source!r}"
        raise PluginInstallError(msg)
    return name


def validate_ref(ref: str) -> str:
    """Check a branch, tag or commit name; refuse one that could be read as an option."""
    if not _REF_RE.match(ref) or ".." in ref or ref.endswith(("/", ".lock")):
        msg = f"not a valid ref: {ref!r}"
        raise PluginInstallError(msg)
    return ref


def _check_name(name: str) -> str:
    """A package name must be an identifier and not a keyword."""
    if not name.isidentifier() or keyword.iskeyword(name) or name.startswith("__"):
        msg = f"the package name {name!r} is not a valid plugin package name"
        raise PluginInstallError(msg)
    return name


def find_package(repo: Path) -> tuple[str, Path]:
    """Find the plugin package of a cloned repo from its ``pyproject.toml``.

    Exactly one ``[project.entry-points."bastproxy.plugins"]`` entry is required. Its name is
    the folder name under ``plugins/``; its value is the module, found at
    ``<repo>/src/<module>`` or ``<repo>/<module>``.

    Args:
        repo: The cloned repository.

    Returns:
        The package name and the package folder, relative to ``repo``.

    Raises:
        PluginInstallError: no or several entries, an invalid name or value, or a folder that
            is missing or outside the clone.

    """
    pyproject = repo / "pyproject.toml"
    try:
        data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as exc:
        msg = f"cannot read {pyproject.name} in the repository: {exc}"
        raise PluginInstallError(msg) from exc
    entries = data.get("project", {}).get("entry-points", {}).get(ENTRY_POINT_GROUP)
    if not isinstance(entries, dict) or not entries:
        msg = f'the repository has no [project.entry-points."{ENTRY_POINT_GROUP}"] entry'
        raise PluginInstallError(msg)
    if len(entries) != 1:
        names = ", ".join(sorted(entries))
        msg = (
            f"the repository has {len(entries)} {ENTRY_POINT_GROUP} entries ({names}); "
            "exactly one is required"
        )
        raise PluginInstallError(msg)
    ((name, value),) = entries.items()
    _check_name(name)
    if not isinstance(value, str) or not _MODULE_RE.match(value) or keyword.iskeyword(value):
        msg = f"the entry point value {value!r} is not a top-level package name"
        raise PluginInstallError(msg)
    root = repo.resolve()
    for candidate in (root / "src" / value, root / value):
        resolved = candidate.resolve()
        if not resolved.is_relative_to(root):
            msg = f"the package folder {value!r} is outside the repository"
            raise PluginInstallError(msg)
        if resolved.is_dir() and (resolved / "__init__.py").is_file():
            return name, resolved.relative_to(root)
    msg = f"the package folder for {value!r} was not found in src/ or at the top of the repository"
    raise PluginInstallError(msg)


# ---------------------------------------------------------------------------
# requirements
# ---------------------------------------------------------------------------


def _release(version: str) -> tuple[int, ...] | None:
    """The leading numeric release of a version, or None."""
    match = _RELEASE_RE.match(version.strip().lstrip("vV"))
    if match is None:
        return None
    return tuple(int(part) for part in match.group(0).split("."))


def _pad(left: tuple[int, ...], right: tuple[int, ...]) -> tuple[tuple[int, ...], tuple[int, ...]]:
    size = max(len(left), len(right))
    return left + (0,) * (size - len(left)), right + (0,) * (size - len(right))


def _spec_ok(installed: tuple[int, ...], op: str, wanted: str) -> bool:
    """Whether one specifier holds; one that cannot be read counts as met."""
    if wanted.endswith(".*"):
        prefix = _release(wanted[:-2])
        if prefix is None or op not in ("==", "!="):
            return True
        match = installed[: len(prefix)] == prefix
        return match if op == "==" else not match
    target = _release(wanted)
    if target is None:
        return True
    have, want = _pad(installed, target)
    if op in ("==", "==="):
        return have == want
    if op == "!=":
        return have != want
    if op == ">=":
        return have >= want
    if op == "<=":
        return have <= want
    if op == ">":
        return have > want
    if op == "<":
        return have < want
    if op == "~=" and len(target) >= 2:
        upper = (*target[:-2], target[-2] + 1)
        have_u, upper_u = _pad(installed, upper)
        return have >= want and have_u < upper_u
    return True


def unmet_requirements(requirements: Sequence[str]) -> list[str]:
    """The requirements that are missing or too old in this environment.

    ``bastproxy`` itself and requirements with an environment marker are skipped.
    """
    unmet: list[str] = []
    for requirement in requirements:
        if ";" in requirement:
            continue
        match = _REQ_RE.match(requirement)
        if match is None:
            continue
        dist, rest = match.group(1), match.group(2).strip()
        if re.sub(r"[-_.]+", "-", dist).lower() == "bastproxy":
            continue
        try:
            installed_text = importlib.metadata.version(dist)
        except importlib.metadata.PackageNotFoundError:
            unmet.append(requirement.strip())
            continue
        installed = _release(installed_text)
        if installed is None or not rest:
            continue
        specs = [part.strip() for part in rest.strip("()").split(",") if part.strip()]
        for spec in specs:
            spec_match = _SPEC_RE.match(spec)
            if spec_match is not None and not _spec_ok(
                installed, spec_match.group(1), spec_match.group(2)
            ):
                unmet.append(requirement.strip())
                break
    return unmet


def _read_requirements(repo: Path) -> list[str]:
    """The ``[project] dependencies`` of the repo, or an empty list."""
    try:
        data = tomllib.loads((repo / "pyproject.toml").read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
        return []
    deps = data.get("project", {}).get("dependencies", [])
    return [dep for dep in deps if isinstance(dep, str)] if isinstance(deps, list) else []


def _report_requirements(repo: Path) -> None:
    """Print a ``uv pip install`` line for each missing or too-old requirement."""
    unmet = unmet_requirements(_read_requirements(repo))
    if not unmet:
        return
    print("Install the dependencies the package needs, in the environment that runs bastproxy:")
    for requirement in unmet:
        print(f'  uv pip install "{requirement}"')


# ---------------------------------------------------------------------------
# records
# ---------------------------------------------------------------------------


def _paths(home: Path) -> tuple[Path, Path, Path]:
    """The plugins folder, the sources folder and the records file."""
    plugins = home / "plugins"
    sources = plugins / SOURCES_DIRNAME
    return plugins, sources, sources / INSTALLS_FILENAME


def _valid_record(name: str, record: Any) -> bool:
    if not isinstance(record, dict) or not name.isidentifier():
        return False
    if not all(isinstance(record.get(key), str) for key in ("source", "repo", "package", "mode")):
        return False
    if record.get("ref") is not None and not isinstance(record["ref"], str):
        return False
    package = Path(record["package"])
    return (
        bool(_REPO_NAME_RE.match(record["repo"]))
        and ".." not in record["repo"]
        and record["mode"] in _MODES
        and not package.is_absolute()
        and ".." not in package.parts
        and bool(package.parts)
    )


def _load(home: Path) -> dict[str, dict[str, Any]]:
    """Read ``installs.json``; an absent file is an empty record."""
    _, _, path = _paths(home)
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        msg = f"cannot read {path}: {exc}; fix or remove it"
        raise PluginInstallError(msg) from exc
    if not isinstance(data, dict) or not all(_valid_record(k, v) for k, v in data.items()):
        msg = f"{path} is not valid; fix or remove it"
        raise PluginInstallError(msg)
    return data


def _save(home: Path, records: dict[str, dict[str, Any]]) -> None:
    """Write ``installs.json`` atomically."""
    _, sources, path = _paths(home)
    sources.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".json.tmp")
    temp.write_text(json.dumps(records, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    temp.replace(path)


def _clear_readonly_and_retry(func: Any, path: str, exc: BaseException) -> None:
    """``shutil.rmtree`` error handler: clear the read-only bit and retry once.

    Git marks files under ``.git/objects`` read-only, and Windows refuses to
    delete them. Anything that is not a permission failure is re-raised.
    """
    if not isinstance(exc, PermissionError):
        raise exc
    os.chmod(path, stat.S_IWRITE)
    func(path)


def _rmtree(path: Path) -> None:
    """Delete a folder tree, including read-only files such as git objects (#996)."""
    shutil.rmtree(path, onexc=_clear_readonly_and_retry)


def _remove_path(path: Path) -> None:
    """Remove a symlink, file or folder; a missing path is fine."""
    if path.is_symlink() or path.is_file():
        path.unlink()
    elif path.exists():
        _rmtree(path)


def _place(plugins: Path, name: str, package_dir: Path, mode: str) -> str:
    """Link (or copy) ``package_dir`` as ``plugins/<name>``; returns the mode used."""
    target = plugins / name
    if mode == "link":
        relative = os.path.relpath(package_dir, plugins)
        try:
            target.symlink_to(relative, target_is_directory=True)
        except OSError:
            _remove_path(target)
        else:
            return "link"
    shutil.copytree(package_dir, target)
    return "copy"


# ---------------------------------------------------------------------------
# generated version file
# ---------------------------------------------------------------------------


def _version_file_setting(repo: Path) -> str | None:
    """The version file a build hook would write: hatch-vcs or setuptools-scm; None if unset."""
    try:
        data = tomllib.loads((repo / "pyproject.toml").read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
        return None
    tool = data.get("tool")
    if not isinstance(tool, dict):
        return None
    candidates: list[Any] = []
    with contextlib.suppress(KeyError, TypeError):
        candidates.append(tool["hatch"]["build"]["hooks"]["vcs"]["version-file"])
    scm = tool.get("setuptools_scm")
    if isinstance(scm, dict):
        candidates.extend([scm.get("version_file"), scm.get("write_to")])
    for value in candidates:
        if isinstance(value, str) and value:
            return value
    return None


def _version_file_path(repo: Path, setting: str) -> Path:
    """Resolve a version-file setting inside ``repo``.

    Raises:
        PluginInstallError: the path is absolute, climbs out with ``..`` or escapes by a symlink.

    """
    relative = Path(setting)
    parts = re.split(r"[\\/]", setting)
    if relative.is_absolute() or relative.drive or setting.startswith(("/", "\\")) or ".." in parts:
        msg = (
            f"the version file {setting!r} in pyproject.toml must be a relative path "
            "inside the repository"
        )
        raise PluginInstallError(msg)
    root = repo.resolve()
    target = (root / relative).resolve()
    if target == root or not target.is_relative_to(root):
        msg = f"the version file {setting!r} in pyproject.toml resolves outside the repository"
        raise PluginInstallError(msg)
    return target


def _bump_last_number(tag: str) -> str:
    """Increment the last run of digits in ``tag`` (setuptools-scm ``guess-next-dev``)."""
    matches = list(re.finditer(r"\d+", tag))
    if not matches:
        return f"{tag}0"
    last = matches[-1]
    return f"{tag[: last.start()]}{int(last.group()) + 1}{tag[last.end() :]}"


def _version_tuple(version: str) -> tuple[int | str, ...]:
    """Split a version like setuptools-scm: dotted pieces, then the local part whole."""
    public, _, local = version.partition("+")
    parts: list[int | str] = []
    for piece in public.split("."):
        split = re.match(r"^(\d+)(.+)$", piece)
        if piece.isdigit():
            parts.append(int(piece))
        elif split is not None:
            parts.extend((int(split.group(1)), split.group(2)))
        else:
            parts.append(piece)
    if local:
        parts.append(local)
    return tuple(parts)


def _git_version_fields(repo: Path) -> tuple[str, tuple[int | str, ...]]:
    """The version string and tuple for ``repo``'s HEAD, as hatch-vcs would write them.

    Follows setuptools-scm's default ``guess-next-dev`` version scheme and ``node-and-date``
    local scheme: the tag itself when HEAD is a clean tagged commit, otherwise the tag with
    its last number bumped plus ``.dev<distance>+g<sha>``, with ``.d<YYYYMMDD>`` (UTC) when
    tracked files are modified. Untracked files do not make the tree dirty.
    """
    sha = _run_git(repo, "rev-parse", "--short=9", "HEAD", check=False) or "unknown"
    described = _run_git(repo, "describe", "--tags", "--long", "--abbrev=9", check=False)
    dirty = bool(_run_git(repo, "status", "--porcelain", "--untracked-files=no", check=False))
    date = datetime.datetime.now(datetime.UTC).strftime("%Y%m%d")
    local = f"g{sha}.d{date}" if dirty else f"g{sha}"
    match = re.match(r"^(.+)-(\d+)-g[0-9a-f]+$", described)
    if match is not None:
        tag = match.group(1).removeprefix("v")
        distance = int(match.group(2))
        if distance == 0 and not dirty:
            version = tag
        else:
            version = f"{_bump_last_number(tag)}.dev{distance}+{local}"
    else:
        count = _run_git(repo, "rev-list", "--count", "HEAD", check=False) or "0"
        version = f"0.1.dev{count}+{local}"
    return version, _version_tuple(version)


def _ensure_version_file(repo: Path, *, refresh: bool) -> None:
    """Write the version file a VCS build hook would generate, so the package imports.

    A build hook (hatch-vcs, setuptools-scm) writes a gitignored module such as
    ``_version.py`` that a source checkout lacks. ``install`` writes it when missing and
    never overwrites a file; ``update`` (``refresh``) regenerates it, except when the
    repository tracks the file.

    Raises:
        PluginInstallError: the configured path is not a relative path inside the repository.

    """
    setting = _version_file_setting(repo)
    if setting is None:
        return
    target = _version_file_path(repo, setting)
    if target.exists() or target.is_symlink():
        if not refresh or not target.is_file():
            return
        relative = target.relative_to(repo.resolve()).as_posix()
        if _git_ok(repo, "ls-files", "--error-unmatch", "--", relative):
            return
    version, version_tuple = _git_version_fields(repo)
    content = (
        "# file generated by bastproxy plugin install\n"
        "from __future__ import annotations\n\n"
        '__all__ = ["__version__", "__version_tuple__", "version", "version_tuple"]\n\n'
        f"__version__ = version = {version!r}\n"
        f"__version_tuple__ = version_tuple = {version_tuple!r}\n"
    )
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")


# ---------------------------------------------------------------------------
# operations
# ---------------------------------------------------------------------------


def _checkout_ref(repo: Path, ref: str) -> None:
    """Check out a branch (when ``origin/<ref>`` exists) or detach at a tag or commit."""
    if _git_ok(repo, "rev-parse", "--verify", "--quiet", f"refs/remotes/origin/{ref}"):
        _run_git(repo, "checkout", "--no-guess", "-B", ref, "--track", f"origin/{ref}")
        return
    commit = _run_git(repo, "rev-parse", "--verify", f"{ref}^{{commit}}")
    _run_git(repo, "-c", "advice.detachedHead=false", "checkout", "--detach", commit)


def install(
    home: Path,
    source: str,
    ref: str | None = None,
    *,
    copy: bool = False,
    force: bool = False,
) -> str:
    """Clone a plugin package and link (or copy) it into ``plugins/``.

    Args:
        home: ``BASTPROXY_HOME``.
        source: The repository: an https or ssh URL, scp-style address or local folder.
        ref: A branch, tag or commit to check out; the default branch when None.
        copy: Copy the package folder instead of linking it.
        force: Replace an unmanaged ``plugins/<name>`` (moved to ``.sources/replaced/``).

    Returns:
        The installed package name.

    Raises:
        PluginInstallError: a refused or failed step; nothing is left half-installed.

    """
    source = validate_source(source)
    if ref is not None:
        validate_ref(ref)
    repo = repo_name(source)
    plugins, sources, _ = _paths(home)
    records = _load(home)
    dest = sources / repo
    if dest.exists() or dest.is_symlink():
        msg = f"{dest} already exists; use 'plugin update' or 'plugin remove' first"
        raise PluginInstallError(msg)
    sources.mkdir(parents=True, exist_ok=True)

    work = Path(tempfile.mkdtemp(prefix=".tmp-", dir=sources))
    replaced: Path | None = None
    target: Path | None = None
    placed = False
    try:
        clone = work / repo
        if ref is None:
            _run_git(work, "clone", "--", source, str(clone))
        else:
            _run_git(work, "clone", "--no-checkout", "--", source, str(clone))
            _checkout_ref(clone, ref)
        name, package = find_package(clone)
        _ensure_version_file(clone, refresh=False)
        if name in records:
            msg = f"{name} is already installed; use 'plugin update {name}'"
            raise PluginInstallError(msg)
        target = plugins / name
        occupied = target.exists() or target.is_symlink()
        if occupied and not force:
            msg = (
                f"{target} already exists and is not managed by 'plugin install'; "
                "use --force to move it aside"
            )
            raise PluginInstallError(msg)
        if occupied:
            stamp = datetime.datetime.now(datetime.UTC).strftime("%Y%m%d%H%M%S")
            replaced = sources / REPLACED_DIRNAME / f"{name}-{stamp}"
            replaced.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(target), str(replaced))
        clone.replace(dest)
        placed = True
        mode = _place(plugins, name, dest / package, "copy" if copy else "link")
        records[name] = {
            "source": source,
            "ref": ref,
            "repo": repo,
            "package": package.as_posix(),
            "mode": mode,
        }
        _save(home, records)
    except BaseException:
        if target is not None and (placed or replaced is not None):
            with contextlib.suppress(OSError):
                _remove_path(target)
        if placed:
            with contextlib.suppress(OSError):
                _rmtree(dest)
        if replaced is not None and target is not None:
            with contextlib.suppress(OSError):
                shutil.move(str(replaced), str(target))
        raise
    finally:
        with contextlib.suppress(OSError):
            _rmtree(work)

    print(f"Installed {name} ({mode}) from {source}")
    _report_requirements(dest)
    print("Restart bastproxy, or load the plugins with #bp.core.pluginm.load, to use them.")
    return name


def _is_dirty(repo: Path) -> bool:
    return bool(_run_git(repo, "status", "--porcelain", "--untracked-files=no"))


def _update_one(home: Path, name: str, records: dict[str, dict[str, Any]]) -> None:
    """Update one recorded package."""
    record = records[name]
    plugins, sources, _ = _paths(home)
    repo = sources / record["repo"]
    if not (repo / ".git").exists():
        msg = f"{name}: the clone {repo} is missing; remove it and install again"
        raise PluginInstallError(msg)
    if _is_dirty(repo):
        msg = f"{name}: {repo} has local changes; commit or discard them first"
        raise PluginInstallError(msg)
    before = _run_git(repo, "rev-parse", "HEAD")
    _run_git(repo, "fetch", "--tags", "--force", "origin")
    if _git_ok(repo, "symbolic-ref", "-q", "HEAD"):
        _run_git(repo, "merge", "--ff-only", "@{upstream}")
    elif record.get("ref"):
        _checkout_ref(repo, record["ref"])
    after = _run_git(repo, "rev-parse", "HEAD")

    new_name, package = find_package(repo)
    if new_name != name:
        msg = f"{name}: the repository now names its package {new_name!r}; remove and install again"
        raise PluginInstallError(msg)
    _ensure_version_file(repo, refresh=True)
    if record["mode"] == "copy" or not (plugins / name).is_symlink():
        target = plugins / name
        fresh = plugins / f".{name}.new"
        _remove_path(fresh)
        shutil.copytree(repo / package, fresh)
        _remove_path(target)
        fresh.replace(target)
        record["mode"] = "copy"
    record["package"] = package.as_posix()
    _save(home, records)
    if before == after:
        print(f"{name}: already up to date ({after[:9]})")
    else:
        print(f"{name}: updated {before[:9]} -> {after[:9]}")
    _report_requirements(repo)


def update(home: Path, name: str | None = None) -> int:
    """Update one installed package, or all of them when ``name`` is None.

    Returns:
        The number of packages that failed (errors are printed to stderr).

    Raises:
        PluginInstallError: ``name`` is not installed, or the records cannot be read.

    """
    records = _load(home)
    if name is not None and name not in records:
        msg = f"{name} is not installed by 'plugin install'"
        raise PluginInstallError(msg)
    names = [name] if name is not None else sorted(records)
    if not names:
        print("No plugin packages installed from source.")
    failures = 0
    for item in names:
        try:
            _update_one(home, item, records)
        except PluginInstallError as exc:
            if name is not None:
                raise
            print(f"error: {exc}", file=sys.stderr)
            failures += 1
    return failures


def remove(home: Path, name: str) -> None:
    """Remove an installed package: its link or copy, its clone and its record.

    Raises:
        PluginInstallError: ``name`` was not installed by ``plugin install``.

    """
    records = _load(home)
    if name not in records:
        msg = f"{name} is not installed by 'plugin install'; nothing removed"
        raise PluginInstallError(msg)
    plugins, sources, _ = _paths(home)
    record = records.pop(name)
    _remove_path(plugins / name)
    _remove_path(sources / record["repo"])
    _save(home, records)
    print(f"Removed {name}")


def _package_version(package_dir: Path) -> str:
    """The package's version from git, else its declared ``__version__``, else ``-``."""
    live = packageversion.git_version(package_dir)
    if live:
        return live
    try:
        text = (package_dir / "__init__.py").read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return "-"
    match = _VERSION_ASSIGN_RE.search(text)
    return match.group(1) if match else "-"


def list_installed(home: Path) -> list[dict[str, str]]:
    """Describe each installed package and print a line for it.

    Returns:
        One dict per package: name, source, ref, commit, dirty, version, mode.

    """
    records = _load(home)
    _, sources, _ = _paths(home)
    rows: list[dict[str, str]] = []
    for name in sorted(records):
        record = records[name]
        repo = sources / record["repo"]
        commit = (
            _run_git(repo, "rev-parse", "--short", "HEAD", check=False) if repo.is_dir() else ""
        )
        dirty = (
            bool(_run_git(repo, "status", "--porcelain", "--untracked-files=no", check=False))
            if commit
            else False
        )
        rows.append(
            {
                "name": name,
                "source": record["source"],
                "ref": record.get("ref") or "(default)",
                "commit": commit or "missing",
                "dirty": "yes" if dirty else "no",
                "version": _package_version(repo / record["package"]) if commit else "-",
                "mode": record["mode"],
            }
        )
    if not rows:
        print("No plugin packages installed from source.")
    for row in rows:
        print(
            f"{row['name']}: {row['version']}  {row['mode']}  ref {row['ref']}  "
            f"commit {row['commit']}  dirty {row['dirty']}  from {row['source']}"
        )
    return rows


# ---------------------------------------------------------------------------
# command line
# ---------------------------------------------------------------------------


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="bastproxy plugin", description="Install plugin packages from source."
    )
    commands = parser.add_subparsers(dest="command", required=True)
    inst = commands.add_parser("install", help="clone a plugin package and link it into plugins/")
    inst.add_argument("source", help="https:// or ssh:// URL, user@host:path, or a local folder")
    inst.add_argument("--ref", help="branch, tag or commit to check out")
    inst.add_argument("--copy", action="store_true", help="copy the package instead of linking")
    inst.add_argument(
        "--force", action="store_true", help="move an unmanaged plugins/<name> out of the way"
    )
    upd = commands.add_parser("update", help="update installed packages")
    upd.add_argument("name", nargs="?", help="the package name")
    upd.add_argument("--all", action="store_true", help="update every installed package")
    commands.add_parser("list", help="list installed packages")
    rem = commands.add_parser("remove", help="remove an installed package")
    rem.add_argument("name", help="the package name")
    return parser


def run_cli(argv: Sequence[str], home: Path) -> int:
    """Run ``bastproxy plugin <argv>``.

    Args:
        argv: The arguments after ``plugin``.
        home: ``BASTPROXY_HOME``.

    Returns:
        The exit code: 0 on success, 1 on an error (printed to stderr as ``error: ...``).
        A usage error exits with 2 through argparse.

    """
    parser = _build_parser()
    args = parser.parse_args(list(argv))
    try:
        if args.command == "install":
            install(home, args.source, args.ref, copy=args.copy, force=args.force)
        elif args.command == "update":
            if args.all and args.name is not None:
                parser.error("update takes a package name or --all, not both")
            return 1 if update(home, None if args.all else args.name) else 0
        elif args.command == "list":
            list_installed(home)
        elif args.command == "remove":
            remove(home, args.name)
    except PluginInstallError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0
