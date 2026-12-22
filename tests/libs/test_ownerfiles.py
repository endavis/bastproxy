"""Owner-only modes for new directories, files, plugin data and databases (#1145)."""

import os
import stat
import sys
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from bastproxy.libs import persistentdict
from bastproxy.libs.ownerfiles import make_owner_dir, touch_owner_file
from bastproxy.libs.persistentdict import PersistentDict
from bastproxy.plugins._baseplugin._base import Plugin
from bastproxy.plugins.core.sqldb.libs._sqlite import Sqldb

pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="POSIX permission bits; Windows uses ACLs"
)


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


@pytest.fixture(autouse=True)
def wide_umask() -> Iterator[None]:
    """Run with umask 0, so a mode that is narrow came from the code and not the umask."""
    old = os.umask(0)
    yield
    os.umask(old)


def test_new_directories_at_every_level_are_0700(tmp_path: Path) -> None:
    target = tmp_path / "a" / "b" / "c"
    make_owner_dir(target)
    assert [_mode(p) for p in (tmp_path / "a", tmp_path / "a" / "b", target)] == [0o700] * 3


def test_existing_directories_keep_their_mode(tmp_path: Path) -> None:
    existing = tmp_path / "existing"
    existing.mkdir(mode=0o755)
    existing.chmod(0o755)
    make_owner_dir(existing / "new")
    assert _mode(existing) == 0o755
    assert _mode(existing / "new") == 0o700


def test_touch_creates_0600_and_leaves_an_existing_file(tmp_path: Path) -> None:
    path = tmp_path / "f"
    touch_owner_file(path)
    assert _mode(path) == 0o600
    assert path.read_bytes() == b""
    other = tmp_path / "g"
    other.write_text("keep")
    other.chmod(0o644)
    touch_owner_file(other)
    assert other.read_text() == "keep"
    assert _mode(other) == 0o644


def test_plugin_data_directory_is_0700(tmp_path: Path) -> None:
    data_dir = tmp_path / "data" / "plugins" / "plugins.test.modes"
    info: Any = SimpleNamespace(data_directory=data_dir)
    Plugin("plugins.test.modes", info)
    assert [_mode(p) for p in (data_dir, data_dir.parent, data_dir.parent.parent)] == [0o700] * 3


def test_persistentdict_temp_file_is_0600_before_the_rename(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[int] = []
    real_move = persistentdict.shutil.move

    def spy(src: Any, dst: Any) -> Any:
        seen.append(_mode(Path(src)))
        return real_move(src, dst)

    monkeypatch.setattr(persistentdict.shutil, "move", spy)
    pd = PersistentDict("tests.modes", tmp_path / "d.txt")
    pd["k"] = "v"
    pd.sync()
    assert seen == [0o600]
    assert _mode(tmp_path / "d.txt") == 0o600


def test_persistentdict_survives_a_leftover_temp_file(tmp_path: Path) -> None:
    target = tmp_path / "d.txt"
    leftover = target.with_suffix(".tmp")
    leftover.write_text("partial")
    leftover.chmod(0o666)
    pd = PersistentDict("tests.modes", target)
    pd["k"] = "v"
    pd.sync()
    assert not leftover.exists()
    assert '"k"' in target.read_text(encoding="utf-8")
    assert _mode(target) == 0o600


def test_persistentdict_widens_nothing_on_a_loose_existing_file(tmp_path: Path) -> None:
    target = tmp_path / "d.txt"
    target.write_text("{}")
    target.chmod(0o666)
    pd = PersistentDict("tests.modes", target)
    pd["k"] = "v"
    pd.sync()
    assert _mode(target) == 0o600


def test_database_backup_and_archive_modes(tmp_path: Path) -> None:
    db_dir = tmp_path / "db"
    db = Sqldb("tests.modes", dbname="modes", dbdir=db_dir)
    db.select("SELECT 1 AS one")
    assert _mode(db.db_file) == 0o600
    assert db.backupdb("v1") is True
    archive = db_dir / "archive"
    assert _mode(db_dir) == 0o700
    assert _mode(archive) == 0o700
    assert _mode(archive / "modes_v1.sqlite.zip") == 0o600
    db.close()


def test_wal_files_follow_the_database_mode(tmp_path: Path) -> None:
    db_dir = tmp_path / "db"
    db = Sqldb("tests.modes", dbname="walmodes", dbdir=db_dir, journal_mode="wal")
    db.modify("CREATE TABLE t(x)")
    db.modify("INSERT INTO t(x) VALUES (1)")
    side = [db_dir / "walmodes.sqlite-wal", db_dir / "walmodes.sqlite-shm"]
    assert all(p.exists() for p in side)
    assert {_mode(p) for p in side} == {0o600}
    db.close()
