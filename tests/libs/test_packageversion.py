"""Tests for the live package version lookup (#970)."""

import datetime
import subprocess
import sys
import types
from collections.abc import Iterator
from pathlib import Path

import pytest

from bastproxy.libs import packageversion
from bastproxy.libs.packageversion import (
    format_version,
    git_version,
    package_entries,
    package_entry,
    package_version,
)

ORIGINAL_RUN_GIT = packageversion._run_git
HAS_GIT = packageversion.shutil.which("git") is not None
needs_git = pytest.mark.skipif(not HAS_GIT, reason="git is not installed")
DAY = datetime.date(2026, 12, 5)
SHA = "0123456789abcdef0123456789abcdef01234567"


@pytest.fixture
def real_git(monkeypatch: pytest.MonkeyPatch) -> None:
    """Undo the autouse stub so ``git`` really runs."""
    monkeypatch.setattr(packageversion, "_run_git", ORIGINAL_RUN_GIT)


def _git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", *args],
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout.strip()


def _make_repo(tmp_path: Path) -> Path:
    """A repo with the package ``zzpkg970`` committed once; returns the package directory."""
    repo = tmp_path / "repo"
    pkg = repo / "zzpkg970"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text("__version__ = '1.0'\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "one", "--no-gpg-sign")
    return pkg


def _commit(repo: Path, name: str) -> None:
    (repo / name).write_text(name, encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", name, "--no-gpg-sign")


# --- format_version -------------------------------------------------------


@pytest.mark.parametrize(
    ("tag", "distance", "dirty", "expected"),
    [
        ("1.2.3", 0, False, "1.2.3"),
        ("v1.2.3", 0, False, "1.2.3"),
        ("d1.2", 0, False, "1.2"),
        ("1.2.3", 4, False, "1.2.4.dev4+g012345678"),
        ("1.2.3", 0, True, "1.2.4.dev0+g012345678.d20261205"),
        ("1.2.3", 4, True, "1.2.4.dev4+g012345678.d20261205"),
        (None, 7, False, "0.0.1.dev7+g012345678"),
        (None, 7, True, "0.0.1.dev7+g012345678.d20261205"),
        ("release-1", 0, False, None),
        ("1.2.3rc1", 2, False, None),
    ],
)
def test_format_version(tag: str | None, distance: int, dirty: bool, expected: str | None) -> None:
    assert format_version(tag, distance, SHA, dirty, DAY) == expected


# --- git_version with real repositories -------------------------------------


@needs_git
def test_a_tagged_commit(tmp_path: Path, real_git: None) -> None:
    pkg = _make_repo(tmp_path)
    _git(pkg, "tag", "v1.4.0")
    assert git_version(pkg, DAY) == "1.4.0"


@needs_git
def test_commits_past_a_tag(tmp_path: Path, real_git: None) -> None:
    pkg = _make_repo(tmp_path)
    _git(pkg, "tag", "v1.4.0")
    _commit(pkg.parent, "two.txt")
    _commit(pkg.parent, "three.txt")
    sha = _git(pkg, "rev-parse", "HEAD")
    assert git_version(pkg, DAY) == f"1.4.1.dev2+g{sha[:9]}"


@needs_git
def test_a_dirty_tree_adds_the_date_but_untracked_files_do_not(
    tmp_path: Path, real_git: None
) -> None:
    pkg = _make_repo(tmp_path)
    _git(pkg, "tag", "v1.4.0")
    (pkg / "new.py").write_text("x", encoding="utf-8")
    assert git_version(pkg, DAY) == "1.4.0"
    (pkg / "__init__.py").write_text("__version__ = '2'\n", encoding="utf-8")
    sha = _git(pkg, "rev-parse", "HEAD")
    assert git_version(pkg, DAY) == f"1.4.1.dev0+g{sha[:9]}.d20261205"


@needs_git
def test_a_change_outside_the_package_is_not_dirty(tmp_path: Path, real_git: None) -> None:
    pkg = _make_repo(tmp_path)
    _git(pkg, "tag", "v1.4.0")
    (pkg.parent / "other.txt").write_text("x", encoding="utf-8")
    _git(pkg, "add", "-A")
    assert git_version(pkg, DAY) == "1.4.0"


@needs_git
def test_no_tags_counts_commits_from_zero(tmp_path: Path, real_git: None) -> None:
    pkg = _make_repo(tmp_path)
    _commit(pkg.parent, "two.txt")
    sha = _git(pkg, "rev-parse", "HEAD")
    assert git_version(pkg, DAY) == f"0.0.1.dev2+g{sha[:9]}"


@needs_git
def test_an_unparseable_nearest_tag_gives_none(tmp_path: Path, real_git: None) -> None:
    pkg = _make_repo(tmp_path)
    _git(pkg, "tag", "release-2")
    assert git_version(pkg, DAY) is None


@needs_git
def test_a_directory_outside_a_checkout_gives_none(tmp_path: Path, real_git: None) -> None:
    pkg = tmp_path / "zzpkg970"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    assert git_version(pkg, DAY) is None


@needs_git
def test_an_untracked_package_inside_a_repo_gives_none(tmp_path: Path, real_git: None) -> None:
    pkg = _make_repo(tmp_path)
    other = pkg.parent / "zzver970"
    other.mkdir()
    (other / "__init__.py").write_text("", encoding="utf-8")
    assert git_version(other, DAY) is None


@needs_git
def test_a_git_dir_in_the_environment_is_ignored(
    tmp_path: Path, real_git: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    pkg = _make_repo(tmp_path)
    _git(pkg, "tag", "v1.4.0")
    monkeypatch.setenv("GIT_DIR", str(tmp_path / "nowhere"))
    monkeypatch.setenv("GIT_WORK_TREE", str(tmp_path / "nowhere"))
    assert git_version(pkg, DAY) == "1.4.0"


def test_the_git_environment_drops_repository_variables(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GIT_DIR", "x")
    monkeypatch.setenv("GIT_INDEX_FILE", "x")
    env = packageversion._git_env()
    assert "GIT_DIR" not in env
    assert "GIT_INDEX_FILE" not in env
    assert env["GIT_OPTIONAL_LOCKS"] == "0"


def test_git_missing_gives_none(
    tmp_path: Path, real_git: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(packageversion.shutil, "which", lambda name: None)
    assert git_version(tmp_path, DAY) is None


def test_git_that_cannot_start_or_times_out_gives_none(
    tmp_path: Path, real_git: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(packageversion.shutil, "which", lambda name: "git")

    def boom(*args: object, **kwargs: object) -> None:
        raise OSError("cannot start")

    monkeypatch.setattr(packageversion.subprocess, "run", boom)
    assert git_version(tmp_path, DAY) is None

    def slow(*args: object, **kwargs: object) -> None:
        raise subprocess.TimeoutExpired("git", 2)

    monkeypatch.setattr(packageversion.subprocess, "run", slow)
    assert git_version(tmp_path, DAY) is None


# --- package_version and the cache ------------------------------------------


def test_package_version_falls_back_when_git_gives_nothing(tmp_path: Path) -> None:
    assert package_version(tmp_path, "3.1") == "3.1"


def test_package_version_runs_git_once_per_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[Path] = []

    def fake(directory: Path, today: object = None) -> str:
        calls.append(directory)
        return "9.9.9"

    monkeypatch.setattr(packageversion, "git_version", fake)
    assert package_version(tmp_path, "1") == "9.9.9"
    assert package_version(tmp_path, "1") == "9.9.9"
    assert len(calls) == 1
    packageversion.clear_cache()
    package_version(tmp_path, "1")
    assert len(calls) == 2


def test_a_failing_lookup_falls_back_and_is_cached(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(directory: Path, today: object = None) -> str:
        raise RuntimeError("bad")

    monkeypatch.setattr(packageversion, "git_version", boom)
    assert package_version(tmp_path, "2.0") == "2.0"


def test_proxy_version_falls_back_to_the_package_version() -> None:
    import bastproxy

    assert packageversion.proxy_version() == bastproxy.__version__


# --- package_entry / package_entries ----------------------------------------


def _module(name: str = "zzpkg970", **attrs: object) -> types.ModuleType:
    module = types.ModuleType(name)
    for key, value in attrs.items():
        setattr(module, key, value)
    return module


def test_an_entry_has_name_and_version() -> None:
    assert package_entry("zzpkg970", _module(__version__="1.2")) == {
        "name": "zzpkg970",
        "version": "1.2",
    }


def test_title_and_https_url_are_used() -> None:
    module = _module(__version__="1", __title__="Zed Pkg", __url__="https://example.com/zz")
    assert package_entry("zzpkg970", module) == {
        "name": "Zed Pkg",
        "version": "1",
        "url": "https://example.com/zz",
    }


@pytest.mark.parametrize(
    "url", ["http://example.com", "javascript:alert(1)", "https://", "", 5, "https://" + "a" * 300]
)
def test_a_bad_url_is_dropped(url: object) -> None:
    entry = package_entry("zzpkg970", _module(__version__="1", __url__=url))
    assert entry == {"name": "zzpkg970", "version": "1"}


@pytest.mark.parametrize("version", [None, 3, "", "  ", "x" * 101, "1\n2"])
def test_a_bad_version_skips_the_package(version: object) -> None:
    assert package_entry("zzpkg970", _module(__version__=version)) is None


def test_a_bad_title_falls_back_to_the_module_name() -> None:
    assert package_entry("zzpkg970", _module(__version__="1", __title__="x" * 101)) == {
        "name": "zzpkg970",
        "version": "1",
    }


def test_no_module_or_no_version_attribute_gives_none() -> None:
    assert package_entry("zzpkg970", None) is None
    assert package_entry("zzpkg970", _module()) is None


def test_the_live_version_replaces_the_declared_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(packageversion, "git_version", lambda directory, today=None: "5.0.1.dev3")
    module = _module(__version__="1", __file__=str(tmp_path / "__init__.py"))
    entry = package_entry("zzpkg970", module)
    assert entry is not None
    assert entry["version"] == "5.0.1.dev3"


@pytest.fixture
def modules(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setitem(sys.modules, "zzver970", _module("zzver970", __version__="2"))
    monkeypatch.setitem(
        sys.modules, "zzpkg970", _module("zzpkg970", __version__="1", __title__="Alpha")
    )
    monkeypatch.setitem(sys.modules, "zznone970", _module("zznone970"))

    class Bad(types.ModuleType):
        @property
        def __version__(self) -> str:
            raise RuntimeError("boom")

    monkeypatch.setitem(sys.modules, "zzbad970", Bad("zzbad970"))
    yield


def test_entries_are_sorted_by_name_and_skip_the_unusable(modules: None) -> None:
    names = ["zzver970", "zzpkg970", "zznone970", "zzbad970", "zzmissing970"]
    assert package_entries(names) == [
        {"name": "Alpha", "version": "1"},
        {"name": "zzver970", "version": "2"},
    ]
