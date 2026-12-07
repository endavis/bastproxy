"""Tests for installing plugin packages from source (#972, ADR-0031)."""

import datetime
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

from bastproxy.libs import packageversion, plugininstall
from bastproxy.libs.plugininstall import PluginInstallError

needs_git = pytest.mark.skipif(
    plugininstall.shutil.which("git") is None, reason="git is not installed"
)
posix_only = pytest.mark.skipif(
    sys.platform == "win32", reason="symlinks need privileges on Windows"
)
ORIGINAL_RUN_GIT = packageversion._run_git

PYPROJECT = """[project]
name = "zzrepo"
version = "1.0"
dependencies = [
  "zz-not-installed-972>=1.0",
  "pytest>=0.1",
  "pytest>=999",
  "bastproxy>=1",
  'zzmarker; sys_platform == "nope"',
]

[project.entry-points."bastproxy.plugins"]
zzplug = "zz_pkg"
"""


@pytest.fixture
def real_git(monkeypatch: pytest.MonkeyPatch) -> None:
    """Undo the autouse stub so ``packageversion`` really runs git."""
    monkeypatch.setattr(packageversion, "_run_git", ORIGINAL_RUN_GIT)


def _git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", *args],
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout.strip()


def _commit(repo: Path, message: str) -> None:
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", message, "--no-gpg-sign")


def make_repo(root: Path, name: str = "zzrepo", pyproject: str = PYPROJECT) -> Path:
    repo = root / name
    pkg = repo / "src" / "zz_pkg" / "thing"
    pkg.mkdir(parents=True)
    (repo / "src" / "zz_pkg" / "__init__.py").write_text("__version__ = '1.0'\n", encoding="utf-8")
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    (repo / "pyproject.toml").write_text(pyproject, encoding="utf-8")
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
    _commit(repo, "one")
    return repo


@pytest.fixture
def home(tmp_path: Path) -> Path:
    path = tmp_path / "home"
    (path / "plugins").mkdir(parents=True)
    return path


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    return make_repo(tmp_path / "remote")


def records(home: Path) -> dict[str, dict[str, str]]:
    data: dict[str, dict[str, str]] = json.loads(
        (home / "plugins" / ".sources" / "installs.json").read_text("utf-8")
    )
    return data


# --- validation -----------------------------------------------------------


@pytest.mark.parametrize(
    "source",
    ["https://github.com/a/b.git", "ssh://git@host/a/b", "git@github.com:a/b.git"],
)
def test_valid_remote_sources(source: str) -> None:
    assert plugininstall.validate_source(source) == source


@pytest.mark.parametrize(
    "source",
    [
        "",
        "-oProxy=x",
        "--upload-pack=x",
        "ext::sh -c id",
        "http://x/a",
        "file:///etc",
        "no/such/dir972",
        "https://",
    ],
)
def test_invalid_sources(source: str) -> None:
    with pytest.raises(PluginInstallError):
        plugininstall.validate_source(source)


def test_local_dir_source_is_made_absolute(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "r").mkdir()
    monkeypatch.chdir(tmp_path)
    assert plugininstall.validate_source("r") == str((tmp_path / "r").resolve())


def test_repo_names() -> None:
    assert (
        plugininstall.repo_name("https://github.com/a/bastproxy-aardwolf.git")
        == "bastproxy-aardwolf"
    )
    assert plugininstall.repo_name("git@host:a/b/") == "b"
    with pytest.raises(PluginInstallError):
        plugininstall.repo_name("https://host/a/..")


@pytest.mark.parametrize("ref", ["-x", "a..b", "", "a b", "x.lock"])
def test_invalid_refs(ref: str) -> None:
    with pytest.raises(PluginInstallError):
        plugininstall.validate_ref(ref)


def test_valid_ref() -> None:
    assert plugininstall.validate_ref("release/1.2") == "release/1.2"


# --- find_package -----------------------------------------------------------


def _pyproject_repo(tmp_path: Path, body: str, folder: str | None = "src/zz_pkg") -> Path:
    repo = tmp_path / "r"
    repo.mkdir()
    (repo / "pyproject.toml").write_text(body, encoding="utf-8")
    if folder:
        (repo / folder).mkdir(parents=True)
        (repo / folder / "__init__.py").write_text("", encoding="utf-8")
    return repo


def test_find_package_src_layout(tmp_path: Path) -> None:
    repo = _pyproject_repo(tmp_path, PYPROJECT)
    assert plugininstall.find_package(repo) == ("zzplug", Path("src/zz_pkg"))


def test_find_package_flat_layout(tmp_path: Path) -> None:
    repo = _pyproject_repo(tmp_path, PYPROJECT, folder="zz_pkg")
    assert plugininstall.find_package(repo) == ("zzplug", Path("zz_pkg"))


def entry(body: str) -> str:
    return f'[project.entry-points."bastproxy.plugins"]\n{body}\n'


@pytest.mark.parametrize(
    "body",
    [
        "[project]\nname='x'\n",
        entry('a = "zz_pkg"\nb = "zz_pkg"'),
        entry('"bad-name" = "zz_pkg"'),
        entry('a = "zz_pkg:Thing"'),
        entry('a = "../zz_pkg"'),
        entry('a = "missing_pkg"'),
        entry("a = 3"),
        "not = [toml",
    ],
)
def test_find_package_refusals(tmp_path: Path, body: str) -> None:
    repo = _pyproject_repo(tmp_path, body)
    with pytest.raises(PluginInstallError):
        plugininstall.find_package(repo)


def test_find_package_no_pyproject(tmp_path: Path) -> None:
    with pytest.raises(PluginInstallError):
        plugininstall.find_package(tmp_path)


@posix_only
def test_find_package_symlink_escaping_clone(tmp_path: Path) -> None:
    repo = _pyproject_repo(tmp_path, entry('a = "zz_pkg"'), folder=None)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "__init__.py").write_text("", encoding="utf-8")
    (repo / "zz_pkg").symlink_to(outside, target_is_directory=True)
    with pytest.raises(PluginInstallError, match="outside"):
        plugininstall.find_package(repo)


# --- requirements -----------------------------------------------------------


def test_unmet_requirements() -> None:
    unmet = plugininstall.unmet_requirements(
        [
            "zz-not-installed-972>=1.0",
            "pytest>=0.1",
            "pytest>=999",
            "pytest<0.0.1",
            "bastproxy>=99",
            'zzmarker; sys_platform == "nope"',
            "pytest",
            "pytest[extra]!=0.0.1",
        ]
    )
    assert unmet == ["zz-not-installed-972>=1.0", "pytest>=999", "pytest<0.0.1"]


@pytest.mark.parametrize(
    ("installed", "op", "wanted", "expected"),
    [
        ((1, 2), "==", "1.2.0", True),
        ((1, 2, 3), "==", "1.2.*", True),
        ((1, 3), "==", "1.2.*", False),
        ((1, 3), "!=", "1.2.*", True),
        ((1, 2, 5), "~=", "1.2.3", True),
        ((1, 3, 0), "~=", "1.2.3", False),
        ((2, 0), ">", "1.9", True),
        ((1, 0), "<", "1.0", False),
        ((1, 0), "<=", "1.0", True),
        ((1, 0), ">=", "weird", True),
    ],
)
def test_spec_ok(installed: tuple[int, ...], op: str, wanted: str, expected: bool) -> None:
    assert plugininstall._spec_ok(installed, op, wanted) is expected


# --- install ----------------------------------------------------------------


@needs_git
@posix_only
def test_install_links_package_and_records(
    home: Path, repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert plugininstall.install(home, str(repo)) == "zzplug"
    link = home / "plugins" / "zzplug"
    assert link.is_symlink()
    assert not Path(plugininstall.os.readlink(link)).is_absolute()
    assert (link / "thing" / "__init__.py").is_file()
    assert records(home)["zzplug"] == {
        "source": str(repo.resolve()),
        "ref": None,
        "repo": "zzrepo",
        "package": "src/zz_pkg",
        "mode": "link",
    }
    out = capsys.readouterr().out
    assert 'uv pip install "zz-not-installed-972>=1.0"' in out
    assert 'uv pip install "pytest>=999"' in out
    assert "pytest>=0.1" not in out
    assert 'uv pip install "bastproxy' not in out
    assert "zzmarker" not in out
    assert not list((home / "plugins" / ".sources").glob(".tmp-*"))


@needs_git
def test_install_copy_mode(home: Path, repo: Path) -> None:
    plugininstall.install(home, str(repo), copy=True)
    target = home / "plugins" / "zzplug"
    assert target.is_dir()
    assert not target.is_symlink()
    assert records(home)["zzplug"]["mode"] == "copy"


@needs_git
def test_install_falls_back_to_copy_when_symlink_fails(
    home: Path, repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(self: Path, *args: object, **kwargs: object) -> None:
        raise OSError("no symlinks")

    monkeypatch.setattr(Path, "symlink_to", refuse)
    plugininstall.install(home, str(repo))
    assert not (home / "plugins" / "zzplug").is_symlink()
    assert (home / "plugins" / "zzplug" / "thing").is_dir()
    assert records(home)["zzplug"]["mode"] == "copy"


@needs_git
def test_install_ref_tag_branch_and_commit(tmp_path: Path, repo: Path) -> None:
    first = _git(repo, "rev-parse", "HEAD")
    _git(repo, "tag", "v1")
    (repo / "two.txt").write_text("2", encoding="utf-8")
    _commit(repo, "two")
    _git(repo, "branch", "feature")
    (repo / "three.txt").write_text("3", encoding="utf-8")
    _commit(repo, "three")
    for ref, expected_commit, on_branch in (
        ("v1", first, False),
        (first, first, False),
        ("feature", _git(repo, "rev-parse", "feature"), True),
    ):
        home = tmp_path / f"home-{len(ref)}-{on_branch}"
        (home / "plugins").mkdir(parents=True)
        plugininstall.install(home, str(repo), ref)
        clone = home / "plugins" / ".sources" / "zzrepo"
        assert _git(clone, "rev-parse", "HEAD") == expected_commit
        detached = subprocess.run(
            ["git", "-C", str(clone), "symbolic-ref", "-q", "HEAD"],
            capture_output=True,
            check=False,
        )
        assert (detached.returncode == 0) is on_branch
        assert records(home)["zzplug"]["ref"] == ref


@needs_git
def test_install_unknown_ref_leaves_nothing(home: Path, repo: Path) -> None:
    with pytest.raises(PluginInstallError):
        plugininstall.install(home, str(repo), "nope")
    sources = home / "plugins" / ".sources"
    assert list(sources.iterdir()) == []
    assert not (home / "plugins" / "zzplug").exists()


@needs_git
def test_install_bad_package_leaves_nothing(tmp_path: Path, home: Path) -> None:
    bad = make_repo(tmp_path / "bad", pyproject="[project]\nname='x'\n")
    with pytest.raises(PluginInstallError, match="entry"):
        plugininstall.install(home, str(bad))
    assert list((home / "plugins" / ".sources").iterdir()) == []


@needs_git
def test_install_rolls_back_when_recording_fails(
    home: Path, repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(*_args: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(plugininstall, "_save", boom)
    with pytest.raises(OSError, match="disk full"):
        plugininstall.install(home, str(repo))
    assert not (home / "plugins" / "zzplug").exists()
    assert not (home / "plugins" / "zzplug").is_symlink()
    assert not (home / "plugins" / ".sources" / "zzrepo").exists()


@needs_git
def test_install_refuses_unmanaged_folder_and_force_moves_it(home: Path, repo: Path) -> None:
    mine = home / "plugins" / "zzplug"
    mine.mkdir()
    (mine / "mine.txt").write_text("keep", encoding="utf-8")
    with pytest.raises(PluginInstallError, match="--force"):
        plugininstall.install(home, str(repo))
    assert (mine / "mine.txt").is_file()
    assert list((home / "plugins" / ".sources").iterdir()) == []

    plugininstall.install(home, str(repo), force=True)
    moved = list((home / "plugins" / ".sources" / "replaced").glob("zzplug-*"))
    assert len(moved) == 1
    assert (moved[0] / "mine.txt").read_text("utf-8") == "keep"
    assert (home / "plugins" / "zzplug" / "thing").is_dir()


@needs_git
def test_install_twice_refused(home: Path, repo: Path) -> None:
    plugininstall.install(home, str(repo))
    with pytest.raises(PluginInstallError, match="already exists"):
        plugininstall.install(home, str(repo))


@needs_git
def test_install_same_package_from_other_repo_refused(
    tmp_path: Path, home: Path, repo: Path
) -> None:
    plugininstall.install(home, str(repo))
    other = make_repo(tmp_path / "other", name="zzother")
    with pytest.raises(PluginInstallError, match="already installed"):
        plugininstall.install(home, str(other))
    assert not (home / "plugins" / ".sources" / "zzother").exists()


# --- update, list, remove ---------------------------------------------------


@needs_git
def test_update_fast_forwards_branch(
    home: Path, repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    plugininstall.install(home, str(repo))
    (repo / "src" / "zz_pkg" / "new.py").write_text("x = 1\n", encoding="utf-8")
    _commit(repo, "two")
    capsys.readouterr()
    assert plugininstall.update(home, "zzplug") == 0
    assert (home / "plugins" / "zzplug" / "new.py").is_file()
    assert "updated" in capsys.readouterr().out
    plugininstall.update(home, "zzplug")
    assert "already up to date" in capsys.readouterr().out


@needs_git
def test_update_retargets_tag_ref(home: Path, repo: Path) -> None:
    _git(repo, "tag", "v1")
    plugininstall.install(home, str(repo), "v1")
    (repo / "two.txt").write_text("2", encoding="utf-8")
    _commit(repo, "two")
    _git(repo, "tag", "-f", "v1")
    plugininstall.update(home, "zzplug")
    clone = home / "plugins" / ".sources" / "zzrepo"
    assert _git(clone, "rev-parse", "HEAD") == _git(repo, "rev-parse", "HEAD")


@needs_git
def test_update_refuses_dirty_checkout(home: Path, repo: Path) -> None:
    plugininstall.install(home, str(repo))
    (home / "plugins" / ".sources" / "zzrepo" / "pyproject.toml").write_text("x", encoding="utf-8")
    with pytest.raises(PluginInstallError, match="local changes"):
        plugininstall.update(home, "zzplug")


@needs_git
def test_update_copy_mode_refreshes_copy(home: Path, repo: Path) -> None:
    plugininstall.install(home, str(repo), copy=True)
    (repo / "src" / "zz_pkg" / "new.py").write_text("x = 1\n", encoding="utf-8")
    _commit(repo, "two")
    plugininstall.update(home, "zzplug")
    target = home / "plugins" / "zzplug"
    assert (target / "new.py").is_file()
    assert not target.is_symlink()
    assert not (home / "plugins" / ".zzplug.new").exists()


@needs_git
def test_update_all_counts_failures(
    home: Path, repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    plugininstall.install(home, str(repo))
    (home / "plugins" / ".sources" / "zzrepo" / "pyproject.toml").write_text("x", encoding="utf-8")
    assert plugininstall.update(home) == 1
    assert "error:" in capsys.readouterr().err


def test_update_unknown_name_and_empty(home: Path, capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(PluginInstallError, match="not installed"):
        plugininstall.update(home, "nope")
    assert plugininstall.update(home) == 0
    assert "No plugin packages" in capsys.readouterr().out


@needs_git
def test_remove_managed_only(home: Path, repo: Path) -> None:
    plugininstall.install(home, str(repo))
    plugininstall.remove(home, "zzplug")
    assert not (home / "plugins" / "zzplug").exists()
    assert not (home / "plugins" / "zzplug").is_symlink()
    assert not (home / "plugins" / ".sources" / "zzrepo").exists()
    assert records(home) == {}
    (home / "plugins" / "mine").mkdir()
    with pytest.raises(PluginInstallError, match="not installed"):
        plugininstall.remove(home, "mine")
    assert (home / "plugins" / "mine").is_dir()


@needs_git
def test_list_reports_source_ref_commit_dirty_and_version(home: Path, repo: Path) -> None:
    assert plugininstall.list_installed(home) == []
    plugininstall.install(home, str(repo))
    (row,) = plugininstall.list_installed(home)
    assert row["name"] == "zzplug"
    assert row["source"] == str(repo.resolve())
    assert row["ref"] == "(default)"
    assert row["commit"] == _git(repo, "rev-parse", "--short", "HEAD")
    assert row["dirty"] == "no"
    assert row["version"] == "1.0"  # git_version is stubbed; falls back to __version__
    (home / "plugins" / ".sources" / "zzrepo" / "pyproject.toml").write_text("x", encoding="utf-8")
    assert plugininstall.list_installed(home)[0]["dirty"] == "yes"


@needs_git
def test_list_uses_git_version_when_available(home: Path, repo: Path, real_git: None) -> None:
    _git(repo, "tag", "v1.0.0")
    plugininstall.install(home, str(repo), copy=False)
    (row,) = plugininstall.list_installed(home)
    assert row["version"] == "1.0.0"


# --- records and CLI --------------------------------------------------------


@pytest.mark.parametrize(
    "content",
    [
        "{not json",
        "[]",
        '{"zzplug": {"source": "s", "repo": "../x", "package": "p", "mode": "link", "ref": null}}',
        '{"zzplug": {"source": "s", "repo": "r", "package": "../p", "mode": "link", "ref": null}}',
        '{"zzplug": {"source": "s", "repo": "r", "package": "p", "mode": "weird", "ref": null}}',
    ],
)
def test_corrupt_records_refused(home: Path, content: str) -> None:
    sources = home / "plugins" / ".sources"
    sources.mkdir()
    (sources / "installs.json").write_text(content, encoding="utf-8")
    with pytest.raises(PluginInstallError):
        plugininstall.list_installed(home)


def test_git_env_hardening(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GIT_DIR", "/elsewhere")
    env = plugininstall._git_env()
    assert "GIT_DIR" not in env
    assert env["GIT_TERMINAL_PROMPT"] == "0"
    assert env["GIT_ALLOW_PROTOCOL"] == "file:https:ssh"


def test_run_git_error_carries_stderr(tmp_path: Path) -> None:
    with pytest.raises(PluginInstallError, match=r"not a git repository|fatal"):
        plugininstall._run_git(tmp_path, "-C", str(tmp_path), "status", "--porcelain")


@needs_git
def test_run_cli_exit_codes(home: Path, repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert plugininstall.run_cli(["list"], home) == 0
    assert plugininstall.run_cli(["install", str(repo)], home) == 0
    assert plugininstall.run_cli(["list"], home) == 0
    assert "zzplug" in capsys.readouterr().out
    assert plugininstall.run_cli(["update", "--all"], home) == 0
    assert plugininstall.run_cli(["update"], home) == 0
    assert plugininstall.run_cli(["remove", "zzplug"], home) == 0
    assert plugininstall.run_cli(["remove", "zzplug"], home) == 1
    assert capsys.readouterr().err.startswith("error: ")
    assert plugininstall.run_cli(["install", "--", "-bad"], home) == 1


def test_run_cli_usage_errors(home: Path) -> None:
    with pytest.raises(SystemExit) as exc:
        plugininstall.run_cli([], home)
    assert exc.value.code == 2
    with pytest.raises(SystemExit) as exc2:
        plugininstall.run_cli(["update", "zzplug", "--all"], home)
    assert exc2.value.code == 2


# --- generated version file (hatch-vcs / setuptools-scm) -------------------

VERSION_PYPROJECT = (
    PYPROJECT
    + """
[tool.hatch.build.hooks.vcs]
version-file = "src/zz_pkg/_version.py"
"""
)


def _load_version_module(path: Path) -> dict[str, object]:
    namespace: dict[str, object] = {}
    exec(compile(path.read_text("utf-8"), str(path), "exec"), namespace)
    return namespace


@needs_git
def test_version_file_written_and_importable(home: Path, tmp_path: Path) -> None:
    repo = make_repo(tmp_path / "remote", pyproject=VERSION_PYPROJECT)
    _git(repo, "tag", "v1.2.3")
    plugininstall.install(home, str(repo))
    version_file = home / "plugins" / "zzplug" / "_version.py"
    assert version_file.is_file()
    namespace = _load_version_module(version_file)
    assert namespace["__version__"] == "1.2.3"
    assert namespace["version"] == "1.2.3"
    assert namespace["__version_tuple__"] == (1, 2, 3)
    assert namespace["version_tuple"] == (1, 2, 3)


@needs_git
def test_version_file_no_tags_fallback(home: Path, tmp_path: Path) -> None:
    repo = make_repo(tmp_path / "remote", pyproject=VERSION_PYPROJECT)
    plugininstall.install(home, str(repo))
    namespace = _load_version_module(home / "plugins" / "zzplug" / "_version.py")
    sha = _git(repo, "rev-parse", "--short=9", "HEAD")
    count = _git(repo, "rev-list", "--count", "HEAD")
    assert namespace["__version__"] == f"0.1.dev{count}+g{sha}"
    assert namespace["__version_tuple__"] == (0, 1, f"dev{count}", f"g{sha}")


def _utc_dates() -> set[str]:
    """Today's UTC date, tolerant of a midnight rollover during a test."""
    now = datetime.datetime.now(datetime.UTC)
    return {now.strftime("%Y%m%d"), (now + datetime.timedelta(seconds=5)).strftime("%Y%m%d")}


@needs_git
def test_version_fields_exactly_on_tag(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    _git(repo, "tag", "v1.2.3")
    assert plugininstall._git_version_fields(repo) == ("1.2.3", (1, 2, 3))


@needs_git
def test_version_fields_after_tag_bumps_and_adds_dev(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    _git(repo, "tag", "v1.2.3")
    (repo / "extra.txt").write_text("x", encoding="utf-8")
    _commit(repo, "two")
    sha = _git(repo, "rev-parse", "--short=9", "HEAD")
    assert plugininstall._git_version_fields(repo) == (
        f"1.2.4.dev1+g{sha}",
        (1, 2, 4, "dev1", f"g{sha}"),
    )


@needs_git
@pytest.mark.parametrize(
    ("tag", "bumped", "head"),
    [
        ("v2.0rc1", "2.0rc2", (2, 0, "rc2")),
        ("v1.2.3.4", "1.2.3.5", (1, 2, 3, 5)),
        ("5", "6", (6,)),
    ],
)
def test_version_fields_bumps_last_number_of_tag(
    tmp_path: Path, tag: str, bumped: str, head: tuple[int | str, ...]
) -> None:
    repo = make_repo(tmp_path)
    _git(repo, "tag", tag)
    (repo / "extra.txt").write_text("x", encoding="utf-8")
    _commit(repo, "two")
    sha = _git(repo, "rev-parse", "--short=9", "HEAD")
    assert plugininstall._git_version_fields(repo) == (
        f"{bumped}.dev1+g{sha}",
        (*head, "dev1", f"g{sha}"),
    )


@needs_git
def test_version_fields_no_tags_counts_commits(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    (repo / "extra.txt").write_text("x", encoding="utf-8")
    _commit(repo, "two")
    sha = _git(repo, "rev-parse", "--short=9", "HEAD")
    assert plugininstall._git_version_fields(repo) == (
        f"0.1.dev2+g{sha}",
        (0, 1, "dev2", f"g{sha}"),
    )


@needs_git
def test_version_fields_dirty_after_tag_adds_utc_date(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    _git(repo, "tag", "v1.2.3")
    (repo / "extra.txt").write_text("x", encoding="utf-8")
    _commit(repo, "two")
    (repo / "extra.txt").write_text("changed", encoding="utf-8")
    sha = _git(repo, "rev-parse", "--short=9", "HEAD")
    version, version_tuple = plugininstall._git_version_fields(repo)
    match = re.fullmatch(rf"1\.2\.4\.dev1\+g{sha}\.d(\d{{8}})", version)
    assert match is not None
    assert match.group(1) in _utc_dates()
    assert version_tuple == (1, 2, 4, "dev1", f"g{sha}.d{match.group(1)}")


@needs_git
def test_version_fields_dirty_on_tag_is_dev0_of_next(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    _git(repo, "tag", "v5")
    (repo / "pyproject.toml").write_text(PYPROJECT + "# edit\n", encoding="utf-8")
    sha = _git(repo, "rev-parse", "--short=9", "HEAD")
    version, version_tuple = plugininstall._git_version_fields(repo)
    match = re.fullmatch(rf"6\.dev0\+g{sha}\.d(\d{{8}})", version)
    assert match is not None
    assert version_tuple == (6, "dev0", f"g{sha}.d{match.group(1)}")


@needs_git
def test_version_fields_untracked_files_are_not_dirty(tmp_path: Path) -> None:
    repo = make_repo(tmp_path)
    _git(repo, "tag", "v1.2.3")
    (repo / "untracked.txt").write_text("x", encoding="utf-8")
    assert plugininstall._git_version_fields(repo) == ("1.2.3", (1, 2, 3))


@needs_git
def test_no_version_config_writes_nothing(home: Path, repo: Path) -> None:
    plugininstall.install(home, str(repo))
    assert not (home / "plugins" / "zzplug" / "_version.py").exists()


@needs_git
def test_setuptools_scm_setting_is_read(home: Path, tmp_path: Path) -> None:
    pyproject = PYPROJECT + '\n[tool.setuptools_scm]\nversion_file = "src/zz_pkg/_v.py"\n'
    repo = make_repo(tmp_path / "remote", pyproject=pyproject)
    plugininstall.install(home, str(repo))
    assert (home / "plugins" / "zzplug" / "_v.py").is_file()


@needs_git
@pytest.mark.parametrize("setting", ["../x.py", "src/../../x.py", "/abs/x.py", "src/zz_pkg/.."])
def test_version_file_bad_path_rejected(home: Path, tmp_path: Path, setting: str) -> None:
    pyproject = PYPROJECT + f'\n[tool.hatch.build.hooks.vcs]\nversion-file = "{setting}"\n'
    repo = make_repo(tmp_path / "remote", pyproject=pyproject)
    with pytest.raises(PluginInstallError, match="version file"):
        plugininstall.install(home, str(repo))
    assert not (home / "plugins" / "zzplug").exists()
    assert not (home / "plugins" / ".sources" / "zzrepo").exists()
    assert not (tmp_path / "x.py").exists()


@needs_git
@posix_only
def test_version_file_symlink_escape_rejected(home: Path, tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    repo = make_repo(tmp_path / "remote", pyproject=VERSION_PYPROJECT)
    (repo / "src" / "zz_pkg" / "_version.py").symlink_to(outside / "v.py")
    _commit(repo, "link")
    with pytest.raises(PluginInstallError, match="outside the repository"):
        plugininstall.install(home, str(repo))
    assert not (outside / "v.py").exists()


@needs_git
def test_existing_version_file_not_overwritten_on_install(home: Path, tmp_path: Path) -> None:
    repo = make_repo(tmp_path / "remote", pyproject=VERSION_PYPROJECT)
    (repo / "src" / "zz_pkg" / "_version.py").write_text("__version__ = 'kept'\n", encoding="utf-8")
    _commit(repo, "versioned")
    plugininstall.install(home, str(repo))
    text = (home / "plugins" / "zzplug" / "_version.py").read_text("utf-8")
    assert text == "__version__ = 'kept'\n"


@needs_git
def test_version_file_refreshed_on_update(home: Path, tmp_path: Path) -> None:
    repo = make_repo(tmp_path / "remote", pyproject=VERSION_PYPROJECT)
    _git(repo, "tag", "v1.0.0")
    plugininstall.install(home, str(repo))
    (repo / "two.txt").write_text("2", encoding="utf-8")
    _commit(repo, "two")
    _git(repo, "tag", "v2.0.0")
    plugininstall.update(home, "zzplug")
    namespace = _load_version_module(home / "plugins" / "zzplug" / "_version.py")
    assert namespace["__version__"] == "2.0.0"


@needs_git
def test_copy_mode_includes_version_file(home: Path, tmp_path: Path) -> None:
    repo = make_repo(tmp_path / "remote", pyproject=VERSION_PYPROJECT)
    _git(repo, "tag", "v1.0.0")
    plugininstall.install(home, str(repo), copy=True)
    target = home / "plugins" / "zzplug"
    assert not target.is_symlink()
    assert _load_version_module(target / "_version.py")["__version__"] == "1.0.0"
    (repo / "two.txt").write_text("2", encoding="utf-8")
    _commit(repo, "two")
    _git(repo, "tag", "v1.1.0")
    plugininstall.update(home, "zzplug")
    assert _load_version_module(target / "_version.py")["__version__"] == "1.1.0"


def _tree_with_readonly_file(root: Path) -> Path:
    tree = root / "tree"
    (tree / "sub").mkdir(parents=True)
    (tree / "plain.txt").write_text("x", encoding="utf-8")
    locked = tree / "sub" / "locked.txt"
    locked.write_text("y", encoding="utf-8")
    locked.chmod(0o444)
    return tree


def _fail_on_readonly_unlink(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make ``os.unlink`` refuse read-only files the way Windows does."""
    real_unlink = plugininstall.os.unlink

    def fake_unlink(path: str, *args: object, **kwargs: object) -> None:
        mode = plugininstall.os.stat(path, dir_fd=kwargs.get("dir_fd")).st_mode  # type: ignore[arg-type]
        if not mode & plugininstall.stat.S_IWUSR:
            raise PermissionError(13, "Access is denied", path)
        real_unlink(path, *args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(plugininstall.os, "unlink", fake_unlink)


def test_rmtree_removes_tree_with_readonly_file(tmp_path: Path) -> None:
    tree = _tree_with_readonly_file(tmp_path)
    plugininstall._rmtree(tree)
    assert not tree.exists()


def test_rmtree_retries_after_permission_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tree = _tree_with_readonly_file(tmp_path)
    _fail_on_readonly_unlink(monkeypatch)
    with pytest.raises(PermissionError):
        plugininstall.shutil.rmtree(tree)
    plugininstall._rmtree(tree)
    assert not tree.exists()


def test_rmtree_reraises_other_errors(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        plugininstall._rmtree(tmp_path / "missing")


def test_remove_path_clears_readonly_tree(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    tree = _tree_with_readonly_file(tmp_path)
    _fail_on_readonly_unlink(monkeypatch)
    plugininstall._remove_path(tree)
    assert not tree.exists()
