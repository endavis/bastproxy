"""Tests for the map store, on a real database."""

import json
import os
import sqlite3
import zipfile
from pathlib import Path
from typing import Any

import pytest

from bastproxy.plugins.client.mapper.libs._graph import Exit
from bastproxy.plugins.client.mapper.libs._schema import TABLES
from bastproxy.plugins.client.mapper.libs._store import MapStore, room_differences
from bastproxy.plugins.core.sqldb.libs._sqlite import create_database


@pytest.fixture
def store(tmp_path: Path) -> MapStore:
    """A store on a fresh database."""
    return MapStore(create_database("plugins.client.mapper", "map", TABLES, directory=tmp_path))


def test_tables_created(store: MapStore) -> None:
    """The five tables exist."""
    rows = store.db.select("SELECT name FROM sqlite_master WHERE type = 'table'")
    names = {r["name"] for r in rows}
    assert {t["name"] for t in TABLES} <= names


def test_room_roundtrip_and_list(store: MapStore) -> None:
    """Rooms store, read back and list by name, area and flag."""
    store.upsert_room({"uid": "1", "name": "Main Hall", "area": "a", "flags": ["shop"]})
    store.upsert_room({"uid": "2", "name": "Cellar", "area": "b", "details": {"k": 1}})
    room = store.get_room("1")
    assert room is not None
    assert room["flags"] == ["shop"]
    assert room["details"] == {}
    assert [r["uid"] for r in store.list_rooms(name="hall")] == ["1"]
    assert [r["uid"] for r in store.list_rooms(area="b")] == ["2"]
    assert [r["uid"] for r in store.list_rooms(flag="shop")] == ["1"]
    assert len(store.list_rooms(limit=1)) == 1
    assert store.get_room("zz") is None


def test_values_are_bound_safely(store: MapStore) -> None:
    """Quotes and LIKE wildcards in a name store and search literally."""
    store.upsert_room({"uid": "1", "name": "Bob's 100% room_x"})
    store.upsert_room({"uid": "2", "name": "Bob's 1000 roomyx"})
    assert [r["uid"] for r in store.list_rooms(name="100% room_x")] == ["1"]
    assert [r["uid"] for r in store.list_rooms(name="'s 10")] == ["1", "2"]


def test_list_rooms_exact(store: MapStore) -> None:
    """exact matches the whole name, ignoring case, with wildcards literal (#799)."""
    store.upsert_room({"uid": "1", "name": "Room C"})
    store.upsert_room({"uid": "2", "name": "Room C annex"})
    store.upsert_room({"uid": "3", "name": "100% sure"})
    store.upsert_room({"uid": "4", "name": "100 sure"})
    assert [r["uid"] for r in store.list_rooms("room c", exact=True)] == ["1"]
    assert [r["uid"] for r in store.list_rooms("room c")] == ["1", "2"]
    assert [r["uid"] for r in store.list_rooms("100% SURE", exact=True)] == ["3"]
    assert store.list_rooms("100%", exact=True) == []


def test_exits_roundtrip(store: MapStore) -> None:
    """Requirements round-trip through JSON and unexplored never overwrites known."""
    for requirement in (50, {"level": 5}, None):
        stored = store.upsert_exit(Exit("1", "n", "2", 3, requirement))
        assert stored.requirement == requirement
    store.upsert_exit(Exit("1", "n", "-1"))
    exit_ = store.get_exit("1", "n")
    assert exit_ is not None
    assert exit_.touid == "2"
    store.upsert_exit(Exit("*", "portal", "5"))
    assert [e.dir for e in store.exits_from("*")] == ["portal"]
    assert store.remove_exit("1", "n") is True
    assert store.remove_exit("1", "n") is False


def test_remove_room_cascades(store: MapStore) -> None:
    """Removing a room removes exits from and to it and its note."""
    for uid in ("1", "2"):
        store.upsert_room({"uid": uid})
    store.upsert_exit(Exit("1", "n", "2"))
    store.upsert_exit(Exit("2", "s", "1"))
    store.set_note("2", "hi")
    assert store.remove_room("2") is True
    assert store.exits_from("1") == []
    assert store.exits_from("2") == []
    assert store.get_note("2") is None
    assert store.remove_room("2") is False


def test_areas_and_remove(store: MapStore) -> None:
    """An area removes its rooms."""
    store.add_area("a", "Area", ["x"], {"d": 1})
    store.upsert_room({"uid": "1", "area": "a"})
    store.upsert_room({"uid": "2", "area": "b"})
    area = store.get_area("a")
    assert area is not None
    assert area["flags"] == ["x"]
    assert [a["uid"] for a in store.list_areas()] == ["a"]
    assert store.remove_area("a") == ["1"]
    assert store.get_area("a") is None
    assert store.get_room("2") is not None


def test_unexplored_and_graph(store: MapStore) -> None:
    """Rooms with -1 exits are listed and the graph loads from the database."""
    store.upsert_room({"uid": "1", "area": "a", "flags": ["noportal"]})
    store.upsert_room({"uid": "2", "area": "b"})
    store.upsert_exit(Exit("1", "n", "-1"))
    store.upsert_exit(Exit("2", "s", "1", 2, {"r": 1}))
    assert [r["uid"] for r in store.unexplored()] == ["1"]
    assert store.unexplored("b") == []
    graph = store.load_graph()
    assert graph.room_flags("1") == {"noportal"}
    assert graph.exits_from("2") == [Exit("2", "s", "1", 2, {"r": 1})]
    assert json.loads(store.db.select("SELECT requirement FROM exits")[1]["requirement"]) == {
        "r": 1
    }


def test_room_differences() -> None:
    """Area changes and contradicting exits are reported; -1 and missing stored are not."""
    stored = {"uid": "1", "area": "a"}
    exits = [Exit("1", "n", "2"), Exit("1", "s", "3"), Exit("1", "e", "-1")]
    assert room_differences(None, [], {"uid": "1", "area": "z"}) == {}
    assert room_differences(stored, exits, {"uid": "1", "area": "a"}) == {}
    assert room_differences(stored, exits, {"uid": "1", "area": "b"}) == {"area": ("a", "b")}
    same = {"uid": "1", "exits": {"n": "2", "s": "-1", "e": "9"}}
    assert room_differences(stored, exits, same) == {}
    changed = room_differences(stored, exits, {"uid": "1", "exits": {"n": "7", "s": "3", "w": "4"}})
    assert changed["exits"] == {"n": ("2", "7"), "w": (None, "4"), "e": ("-1", None)}


def test_upsert_exit_keep_details(store: MapStore) -> None:
    """keep_details updates only the touid of an existing exit (#762)."""
    store.upsert_exit(Exit("1", "n", "2", 3, {"level": 100}))
    kept = store.upsert_exit(Exit("1", "n", "2"), keep_details=True)
    assert kept == Exit("1", "n", "2", 3, {"level": 100})
    assert store.upsert_exit(Exit("1", "n", "9"), keep_details=True) == Exit(
        "1", "n", "9", 3, {"level": 100}
    )
    assert store.upsert_exit(Exit("1", "n", "-1"), keep_details=True).touid == "9"
    # the default path still resets them
    assert store.upsert_exit(Exit("1", "n", "9")) == Exit("1", "n", "9", 1, None)
    # a new exit gets the given values
    assert store.upsert_exit(Exit("1", "s", "4", 2, {"k": 1}), keep_details=True) == Exit(
        "1", "s", "4", 2, {"k": 1}
    )


# ---- web page queries (#766) ----


def _fill(store: MapStore) -> None:
    store.add_area("a", "Alpha", [], {})
    store.add_area("empty", "Empty", [], {})
    for uid, name, area in [("1", "Main Hall", "a"), ("2", "Cellar", "a"), ("3", "Hall 100%", "b")]:
        store.upsert_room({"uid": uid, "name": name, "area": area})
    store.upsert_exit(Exit("1", "n", "2"))
    store.upsert_exit(Exit("1", "e", "-1"))
    store.upsert_exit(Exit("1", "w", "-1"))


def test_area_counts(store: MapStore) -> None:
    _fill(store)
    store.upsert_room({"uid": "4", "name": "Lost", "area": ""})
    assert store.area_counts() == [
        {"uid": "a", "name": "Alpha", "rooms": 2, "unexplored": 1},
        {"uid": "b", "name": "", "rooms": 1, "unexplored": 0},
        {"uid": "empty", "name": "Empty", "rooms": 0, "unexplored": 0},
    ]


def test_get_rooms_over_the_chunk_size(store: MapStore) -> None:
    for number in range(1200):
        store.upsert_room({"uid": str(number), "name": f"r{number}"})
    found = store.get_rooms([str(n) for n in range(1200)] + ["missing"])
    assert len(found) == 1200
    assert found["1199"]["name"] == "r1199"
    assert store.get_rooms([]) == {}


def test_search_rooms_name_sort_and_paging(store: MapStore) -> None:
    _fill(store)
    rooms, total = store.search_rooms("hall")
    assert (total, [r["uid"] for r in rooms]) == (2, ["1", "3"])
    rooms, total = store.search_rooms("", sort="name", descending=True, limit=2, offset=1)
    assert (total, [r["uid"] for r in rooms]) == (3, ["3", "2"])
    rooms, _ = store.search_rooms("", filters={"area": "a", "bogus": "x", "name": ""})
    assert [r["uid"] for r in rooms] == ["1", "2"]
    assert store.search_rooms("", sort="not a column; DROP TABLE rooms")[1] == 3


def test_search_rooms_like_wildcards_are_literal(store: MapStore) -> None:
    _fill(store)
    store.upsert_room({"uid": "5", "name": "a_b\\c"})
    assert [r["uid"] for r in store.search_rooms("100%")[0]] == ["3"]
    assert store.search_rooms("%")[1] == 1
    assert [r["uid"] for r in store.search_rooms("_b\\")[0]] == ["5"]
    assert store.search_rooms("Hall_")[1] == 0


def test_search_rooms_injection_like_text_matches_nothing(store: MapStore) -> None:
    _fill(store)
    for text in ["' OR 1=1 --", "x'; DROP TABLE rooms; --"]:
        assert store.search_rooms(text) == ([], 0)
        assert store.search_rooms("", filters={"name": text}) == ([], 0)
    assert store.search_rooms("")[1] == 3


# ---- mismatch handling (#795, #796, #797) ----


def test_room_differences_custom_exit_is_not_removed() -> None:
    """A stored custom exit the update lacks is not reported; a plain one is (#795)."""
    stored = {"uid": "1", "area": "a"}
    exits = [
        Exit("1", "n", "101"),
        Exit("1", "open door;wait(2);north", "105"),
        Exit("1", "north", "106"),
        Exit("1", "enter portal", "107"),
    ]
    assert room_differences(stored, exits[:2], {"uid": "1", "exits": {"n": "101"}}) == {}
    found = room_differences(stored, exits, {"uid": "1", "exits": {"n": "101"}})
    assert found == {"exits": {"north": ("106", None)}}


def test_room_differences_fields() -> None:
    """name, terrain and coordinates are reported; missing or None values are not."""
    stored = {"uid": "1", "name": "Hall", "terrain": "city", "x": 1, "y": 2, "z": 3}
    update = {"uid": "1", "name": "Big Hall", "terrain": None, "x": 1, "y": 5}
    assert room_differences(stored, [], update) == {
        "name": ("Hall", "Big Hall"),
        "y": (2, 5),
    }


def test_room_differences_details_common_keys_only() -> None:
    """details compares the keys both sides have."""
    stored = {"uid": "1", "details": {"details": "x", "old": 1}}
    update = {"uid": "1", "details": {"details": "y", "coord_id": 4, "old": 1}}
    assert room_differences(stored, [], update) == {"details": {"details": ("x", "y")}}
    assert room_differences(stored, [], {"uid": "1", "details": {"new": 1}}) == {}


def test_room_differences_area_needs_both_sides() -> None:
    """An empty stored area or a missing, None or empty update area is no difference."""
    assert room_differences({"uid": "1", "area": ""}, [], {"uid": "1", "area": "a"}) == {}
    stored = {"uid": "1", "area": "a"}
    for update in ({"uid": "1"}, {"uid": "1", "area": None}, {"uid": "1", "area": ""}):
        assert room_differences(stored, [], update) == {}


def test_room_differences_ignoreexits_flag() -> None:
    """A flagged room skips the exits but still reports the area (#797)."""
    stored = {"uid": "1", "area": "a", "flags": ["ignoreexits"]}
    update = {"uid": "1", "area": "b", "exits": {"n": "9"}}
    assert room_differences(stored, [Exit("1", "n", "2")], update) == {"area": ("a", "b")}


def test_room_differences_ignoreexits_on_update_only() -> None:
    """An update that carries ignoreexits is not compared on its exits (#1008)."""
    exits = [Exit("1", "n", "2")]
    stored = {"uid": "1", "area": "a", "flags": []}
    flagged = {"uid": "1", "area": "b", "exits": {"n": "9"}, "flags": ["ignoreexits"]}
    assert room_differences(stored, exits, flagged) == {"area": ("a", "b")}
    plain = {"uid": "1", "exits": {"n": "9"}, "flags": ["shop"]}
    assert room_differences(stored, exits, plain) == {"exits": {"n": ("2", "9")}}
    assert room_differences({"uid": "1"}, exits, {"uid": "1", "exits": {"n": "9"}}) == {
        "exits": {"n": ("2", "9")}
    }


def test_set_room_flags(store: MapStore) -> None:
    """set_room_flags writes only the flags, and load_graph sees them."""
    store.upsert_room({"uid": "1", "name": "Hall", "area": "a", "x": 4, "flags": ["shop"]})
    assert store.set_room_flags("1", ["shop", "ignoreexits"]) is True
    assert store.set_room_flags("zz", ["x"]) is False
    room = store.get_room("1")
    assert room is not None
    assert (room["name"], room["area"], room["x"]) == ("Hall", "a", 4)
    assert room["flags"] == ["shop", "ignoreexits"]
    assert store.load_graph().room_flags("1") == frozenset({"shop", "ignoreexits"})


def _fill_areas(store: MapStore) -> None:
    store.add_area("a", "Area", [], {})
    for uid, area in (("1", "a"), ("2", "a"), ("3", "a"), ("9", "b")):
        store.upsert_room({"uid": uid, "area": area})
    for fromuid, direction, touid in (("1", "n", "2"), ("2", "e", "9"), ("9", "w", "3")):
        store.db.modify(
            "INSERT INTO exits(fromuid, dir, touid) VALUES(?, ?, ?)", (fromuid, direction, touid)
        )
    store.set_note("1", "note one")
    store.set_note("9", "note nine")


def test_remove_area_removes_exits_and_notes_of_its_rooms(store: MapStore) -> None:
    """The exits from and to the area's rooms and their notes go; other rooms keep theirs."""
    _fill_areas(store)
    assert sorted(store.remove_area("a")) == ["1", "2", "3"]
    assert store.db.select("SELECT * FROM exits") == []
    assert store.get_note("1") is None
    assert store.get_note("9") == "note nine"
    assert store.get_area("a") is None
    assert store.get_room("9") is not None


def test_remove_area_failure_leaves_the_area_unchanged(
    store: MapStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A delete that raises part way undoes the earlier deletes (#1131)."""
    _fill_areas(store)
    real = store.db.modify

    def failing(sql: str, data: Any = None) -> Any:
        if sql.startswith("DELETE FROM rooms"):
            raise sqlite3.OperationalError("disk I/O error")
        return real(sql, data)

    monkeypatch.setattr(store.db, "modify", failing)
    with pytest.raises(sqlite3.OperationalError):
        store.remove_area("a")
    monkeypatch.undo()
    assert store.get_area("a") is not None
    assert sorted(r["uid"] for r in store.list_rooms(area="a")) == ["1", "2", "3"]
    assert len(store.db.select("SELECT * FROM exits")) == 3
    assert store.get_note("1") == "note one"


def test_backup_writes_a_zip_in_the_archive(store: MapStore, tmp_path: Path) -> None:
    """backup returns the zip file it wrote."""
    store.upsert_room({"uid": "1"})
    path = store.backup("first")
    assert path == store.backup_path("first")
    assert path is not None
    assert path.is_file()
    assert path.parent == tmp_path / "archive"


def test_backup_returns_none_when_it_fails(store: MapStore) -> None:
    """A refused name gives None."""
    assert store.backup("../escape") is None


# ---- unique backups and pruning (#1152) ----

STAMP = "20300101-090000"


def _zip(store: MapStore, name: str) -> Path:
    """Write a valid zip as the backup ``name`` and return it."""
    path = store.backup_path(name)
    path.parent.mkdir(exist_ok=True)
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("x", name)
    return path


def _scheduled(store: MapStore, stamp: str, counter: int | None = None) -> Path:
    suffix = "" if counter is None else f"-{counter}"
    return _zip(store, f"scheduled-{stamp}{suffix}")


def test_backup_unique_never_reuses_a_name(store: MapStore) -> None:
    """Two backups in the same second get different files."""
    first = store.backup_unique(f"scheduled-{STAMP}")
    second = store.backup_unique(f"scheduled-{STAMP}")
    third = store.backup_unique(f"scheduled-{STAMP}")
    assert first == store.backup_path(f"scheduled-{STAMP}")
    assert second == store.backup_path(f"scheduled-{STAMP}-2")
    assert third == store.backup_path(f"scheduled-{STAMP}-3")
    assert first is not None
    assert first.is_file()
    assert zipfile.is_zipfile(first)


def test_backup_unique_skips_a_leftover_sqlite_file(store: MapStore) -> None:
    """A leftover .sqlite of the same name moves the counter on and is not touched."""
    archive = store.backup_path("x").parent
    archive.mkdir()
    leftover = archive / (store.db.backup_template % f"manual-{STAMP}")
    leftover.write_text("leftover")
    path = store.backup_unique(f"manual-{STAMP}")
    assert path == store.backup_path(f"manual-{STAMP}-2")
    assert leftover.read_text() == "leftover"


@pytest.mark.parametrize("error", [OSError("disk full"), sqlite3.OperationalError("boom")])
def test_backup_unique_leaves_no_partial_files_when_the_copy_fails(
    store: MapStore, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    """A failure while copying removes what it created and keeps older backups."""
    older = _scheduled(store, "20291231-090000")
    real_connect = sqlite3.connect

    def connect(target: Any, *args: Any, **kwargs: Any) -> Any:
        if f"manual-{STAMP}" in str(target):
            raise error
        return real_connect(target, *args, **kwargs)

    monkeypatch.setattr("bastproxy.plugins.core.sqldb.libs._sqlite.sqlite3.connect", connect)
    assert store.backup_unique(f"manual-{STAMP}") is None
    assert sorted(p.name for p in older.parent.iterdir()) == [older.name]


@pytest.mark.parametrize("error", [OSError("disk full"), sqlite3.OperationalError("boom")])
def test_backup_unique_leaves_no_partial_files_when_the_zip_fails(
    store: MapStore, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    """A failure while zipping removes the zip and the full-size copy."""
    older = _scheduled(store, "20291231-090000")

    def broken(*_args: Any, **_kwargs: Any) -> Any:
        raise error

    monkeypatch.setattr("bastproxy.plugins.core.sqldb.libs._sqlite.zipfile.ZipFile", broken)
    assert store.backup_unique(f"manual-{STAMP}") is None
    assert sorted(p.name for p in older.parent.iterdir()) == [older.name]


def _names(store: MapStore) -> list[str]:
    return sorted(p.name for p in store.backup_path("x").parent.iterdir())


def test_prune_keeps_the_newest_and_deletes_older_scheduled(store: MapStore) -> None:
    """With keep=3 the new file and the two before it stay."""
    files = [_scheduled(store, f"2030010{day}-090000") for day in range(1, 6)]
    deleted = store.prune_backups(3, files[-1])
    assert sorted(deleted) == sorted(files[:2])
    assert _names(store) == sorted(f.name for f in files[2:])


def test_prune_never_touches_files_that_are_not_scheduled(store: MapStore, tmp_path: Path) -> None:
    """Every other kind of file survives keep=1."""
    newest = _scheduled(store, "20300105-090000")
    _scheduled(store, "20300101-090000")  # the only one that may go
    survivors = [
        _zip(store, f"before-purge-{STAMP}"),
        _zip(store, f"manual-{STAMP}"),
        _zip(store, "1"),
        _zip(store, f"scheduled-{STAMP}-x"),  # extra suffix
        _zip(store, f"scheduled-{STAMP[:-1]}"),  # missing digit
        _zip(store, f"xscheduled-{STAMP}"),
        _zip(store, f"scheduled-{STAMP}-"),
        _zip(
            store, "scheduled-\uff12\uff10\uff13\uff10\uff10\uff11\uff10\uff11-090000"
        ),  # non-ASCII digits
    ]
    archive = newest.parent
    (archive / (store.db.backup_template % f"scheduled-{STAMP}")).write_text("unzipped")
    (archive / f"other_scheduled-{STAMP}.sqlite.zip").write_bytes(b"PK\x05\x06" + bytes(18))
    (archive / f"map_scheduled-{STAMP}.sqlite.zip.bak").write_text("x")
    (archive / "map_scheduled-20300102-090000.sqlite.zip").mkdir()
    before = set(archive.iterdir()) - {archive / f"map_scheduled-{STAMP}.sqlite.zip"}
    deleted = store.prune_backups(1, newest)
    assert deleted == [archive / f"map_scheduled-{STAMP}.sqlite.zip"]
    assert before <= set(archive.iterdir())
    assert all(s.exists() for s in survivors)


def test_prune_ignores_a_matching_file_that_is_not_a_zip(store: MapStore) -> None:
    """A partial zip is neither counted nor deleted."""
    newest = _scheduled(store, "20300105-090000")
    partial = store.backup_path("scheduled-20300101-090000")
    partial.write_bytes(b"not a zip")
    kept = _scheduled(store, "20300102-090000")
    assert store.prune_backups(2, newest) == []
    assert partial.exists()
    assert kept.exists()


def test_prune_keeps_the_new_file_when_the_clock_moved_back(store: MapStore) -> None:
    """Older files with later stamps go first, the new one is never deleted."""
    later = [_scheduled(store, f"2031010{n}-090000") for n in (1, 2)]
    newest = _scheduled(store, "20300101-090000")
    deleted = store.prune_backups(1, newest)
    assert sorted(deleted) == sorted(later)
    assert _names(store) == [newest.name]


def test_prune_sorts_the_counter_as_a_number_and_ignores_mtime(store: MapStore) -> None:
    """-10 is newer than -2, and a fresh mtime does not save an old file."""
    two = _scheduled(store, STAMP, 2)
    ten = _scheduled(store, STAMP, 10)
    plain = _scheduled(store, STAMP)
    newest = _scheduled(store, "20300102-090000")
    os.utime(plain, (4_000_000_000, 4_000_000_000))
    deleted = store.prune_backups(3, newest)
    assert deleted == [plain]
    assert two.exists()
    assert ten.exists()
    deleted = store.prune_backups(2, newest)
    assert deleted == [two]
    assert ten.exists()


def test_prune_logs_a_failed_delete_and_goes_on(
    store: MapStore, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """One file that cannot be deleted does not stop the others."""
    old = [_scheduled(store, f"2030010{n}-090000") for n in (1, 2, 3)]
    newest = _scheduled(store, "20300105-090000")
    real_unlink = Path.unlink

    def unlink(self: Path, *args: Any, **kwargs: Any) -> None:
        if self == old[1]:
            raise PermissionError("locked")
        real_unlink(self, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", unlink)
    with caplog.at_level("ERROR"):
        deleted = store.prune_backups(1, newest)
    assert sorted(deleted) == sorted([old[0], old[2]])
    assert old[1].exists()
    assert "could not delete the old backup" in caplog.text


def test_prune_logs_a_directory_that_cannot_be_listed(store: MapStore) -> None:
    """A missing archive directory gives an empty list instead of an error."""
    assert store.prune_backups(1, store.backup_path(f"scheduled-{STAMP}")) == []


@pytest.mark.parametrize("keep", [0, -1])
def test_prune_refuses_a_keep_below_one_and_deletes_nothing(store: MapStore, keep: int) -> None:
    """keep of 0 or less raises ValueError."""
    old = _scheduled(store, "20300101-090000")
    newest = _scheduled(store, "20300102-090000")
    with pytest.raises(ValueError, match="keep"):
        store.prune_backups(keep, newest)
    assert old.exists()
    assert newest.exists()


def test_remove_exits_to(store: MapStore) -> None:
    """Every exit between two rooms is removed and returned; others stay."""
    store.upsert_exit(Exit("1", "n", "2"))
    store.upsert_exit(Exit("1", "jump", "2", 3, {"k": 1}))
    store.upsert_exit(Exit("1", "s", "3"))
    store.upsert_exit(Exit("3", "n", "2"))
    removed = store.remove_exits_to("1", "2")
    assert removed == [Exit("1", "jump", "2", 3, {"k": 1}), Exit("1", "n", "2")]
    assert [e.dir for e in store.exits_from("1")] == ["s"]
    assert len(store.exits_from("3")) == 1
    assert store.remove_exits_to("1", "2") == []


def test_rename_exit(store: MapStore) -> None:
    """A rename changes the direction only, and refuses a taken or missing name."""
    store.upsert_exit(Exit("1", "enter", "2", 4, {"k": 1}))
    store.upsert_exit(Exit("1", "other", "3"))
    ident = store.db.select("SELECT exit_id FROM exits WHERE dir = 'enter'")[0]["exit_id"]
    assert store.rename_exit("1", "enter", "other") is None
    assert store.rename_exit("1", "nope", "x") is None
    renamed = store.rename_exit("1", "enter", 'it\'s "new"')
    assert renamed == Exit("1", 'it\'s "new"', "2", 4, {"k": 1})
    assert store.get_exit("1", "enter") is None
    rows = store.db.select("SELECT exit_id FROM exits WHERE dir = ?", ('it\'s "new"',))
    assert rows[0]["exit_id"] == ident
