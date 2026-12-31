# Project: bastproxy
# Filename: plugins/client/mapper/libs/_store.py
#
# File Description: reads and writes the map database
#
# By: Bast
"""Reads and writes the map database (ADR-0021).

``MapStore`` is duck-typed on the ``select`` and ``modify`` methods of the sqldb
``Sqldb`` class, so this module never imports the sqldb plugin. Every value goes in
through bound parameters.
"""

import json
import logging
import re
import zipfile
from collections.abc import Iterable, Mapping, Sequence
from contextlib import AbstractContextManager
from pathlib import Path
from typing import Any, Protocol

from ._batch import BatchResult, exit_problem, merge_exit, merge_room, normalize_room
from ._graph import Exit, MapGraph
from ._schema import IGNORE_EXITS_FLAG, INDEX_SQL, PLAIN_DIRECTIONS, UNKNOWN_UID

SCHEDULED_BACKUP = "scheduled"


class Database(Protocol):
    """The two methods of ``Sqldb`` the store uses."""

    def select(
        self, sql_statement: str, params: Sequence[Any] | Mapping[str, Any] = ()
    ) -> list[dict[str, Any]]:
        """Run a select statement."""
        ...

    def modify(self, sql_statement: str, data: Any = None) -> tuple[int | None, Any]:
        """Run a statement that changes the database."""
        ...

    def modifymany(self, sql_statement: str, data: Any = None) -> tuple[int | None, Any]:
        """Run a statement for many rows, all or none."""
        ...

    def transaction(self) -> AbstractContextManager[None]:
        """Run several statements in one commit."""
        ...

    backup_template: str
    database_data_directory: Path

    def backupdb(self, postname: str | int) -> bool:
        """Back up the database to ``archive/<backup_template % postname>.zip``."""
        ...


UPSERT_EXIT_SQL = (
    "INSERT INTO exits(fromuid, dir, touid, cost, requirement) VALUES(?, ?, ?, ?, ?) "
    "ON CONFLICT(fromuid, dir) DO UPDATE SET "
    "touid = CASE WHEN excluded.touid = '-1' THEN exits.touid ELSE excluded.touid END, "
    "cost = excluded.cost, requirement = excluded.requirement"
)
UPSERT_EXIT_KEEP_SQL = (
    "INSERT INTO exits(fromuid, dir, touid, cost, requirement) VALUES(?, ?, ?, ?, ?) "
    "ON CONFLICT(fromuid, dir) DO UPDATE SET "
    "touid = CASE WHEN excluded.touid = '-1' THEN exits.touid ELSE excluded.touid END"
)
UPSERT_ROOM_SQL = (
    "INSERT OR REPLACE INTO rooms(uid, name, area, terrain, x, y, z, flags, details) "
    "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?)"
)
SELECT_CHUNK = 500

# The web find page: column name -> the sql column. Only these fixed fragments reach a
# statement; the values (the name and the filters) are always bound parameters.
SEARCH_COLUMNS = {"uid": "uid", "name": "name", "area": "area", "terrain": "terrain"}


def _select_in(db: Database, sql: str, values: Sequence[str]) -> list[dict[str, Any]]:
    """Run ``sql`` (with one ``{marks}`` placeholder list) for ``values``, in chunks."""
    rows: list[dict[str, Any]] = []
    for start in range(0, len(values), SELECT_CHUNK):
        chunk = values[start : start + SELECT_CHUNK]
        rows.extend(db.select(sql.format(marks=", ".join("?" * len(chunk))), chunk))
    return rows


def _like(text: str) -> str:
    """Escape ``text`` for a LIKE pattern that uses ``ESCAPE '\\'``."""
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _row_to_exit(row: Mapping[str, Any]) -> Exit:
    """Build an Exit from an exits row."""
    requirement = json.loads(row["requirement"]) if row["requirement"] is not None else None
    return Exit(row["fromuid"], row["dir"], row["touid"], row["cost"], requirement)


def _row_to_room(row: Mapping[str, Any]) -> dict[str, Any]:
    """Build a room dict from a rooms row."""
    room = dict(row)
    room["flags"] = json.loads(room["flags"] or "[]")
    room["details"] = json.loads(room["details"] or "{}")
    return room


def room_differences(
    stored_room: Mapping[str, Any] | None,
    stored_exits: Iterable[Exit],
    update: Mapping[str, Any],
) -> dict[str, Any]:
    """Compare a room update with what is stored.

    Returns a dict with these keys, each present only when it differs:

    - ``name``, ``terrain``, ``x``, ``y``, ``z`` as ``(old, new)``. An update value that
      is missing or ``None`` is not compared.
    - ``details`` as ``{key: (old, new)}``, for the keys both sides have.
    - ``area`` as ``(old, new)``, only when both areas are non-empty.
    - ``exits`` as ``{direction: (old touid, new touid)}`` for an exit whose known touid
      differs, or a direction present on one side only (``None`` for the missing side).
      A stored exit that the update lacks is reported only when it is a plain direction,
      never a custom exit. An unexplored touid (``-1``) on either side is never a
      difference. Exits are only compared when the update has an ``exits`` key, and
      not at all when the stored room or the update has the ``ignoreexits`` flag.

    A room that is not stored has no differences.
    """
    differences: dict[str, Any] = {}
    if stored_room is None:
        return differences
    for key in ("name", "terrain", "x", "y", "z"):
        new = update.get(key)
        if new is not None and new != stored_room.get(key):
            differences[key] = (stored_room.get(key), new)
    new_details = update.get("details")
    if isinstance(new_details, Mapping):
        old_details = stored_room.get("details") or {}
        changed = {
            key: (old_details[key], value)
            for key, value in new_details.items()
            if key in old_details and value is not None and old_details[key] != value
        }
        if changed:
            differences["details"] = changed
    old_area = stored_room.get("area")
    new_area = update.get("area")
    if old_area and new_area and old_area != new_area:
        differences["area"] = (old_area, new_area)
    ignore_exits = IGNORE_EXITS_FLAG in (stored_room.get("flags") or []) or IGNORE_EXITS_FLAG in (
        update.get("flags") or []
    )
    if "exits" in update and not ignore_exits:
        stored = {exit_.dir: exit_.touid for exit_ in stored_exits}
        given = {str(d): str(t) for d, t in update["exits"].items()}
        exits: dict[str, tuple[str | None, str | None]] = {}
        for direction, touid in given.items():
            if direction not in stored:
                exits[direction] = (None, touid)
            elif UNKNOWN_UID not in (stored[direction], touid) and stored[direction] != touid:
                exits[direction] = (stored[direction], touid)
        for direction, touid in stored.items():
            if direction not in given and direction in PLAIN_DIRECTIONS:
                exits[direction] = (touid, None)
        if exits:
            differences["exits"] = exits
    return differences


class MapStore:
    """Rooms, areas, exits and notes in the map database."""

    def __init__(self, db: Database) -> None:
        """Initialize the store and make sure the indexes exist."""
        self.db = db
        for statement in INDEX_SQL:
            self.db.modify(statement)

    # areas
    def add_area(
        self, uid: str, name: str, flags: Iterable[str], details: Mapping[str, Any]
    ) -> None:
        """Add an area or replace it."""
        self.db.modify(
            "INSERT OR REPLACE INTO areas(uid, name, flags, details) VALUES(?, ?, ?, ?)",
            (uid, name, json.dumps(list(flags)), json.dumps(dict(details))),
        )

    def get_area(self, uid: str) -> dict[str, Any] | None:
        """Get an area or None."""
        rows = self.db.select("SELECT * FROM areas WHERE uid = ?", (uid,))
        return _row_to_room(rows[0]) if rows else None

    def list_areas(self) -> list[dict[str, Any]]:
        """List all areas by uid."""
        return [_row_to_room(r) for r in self.db.select("SELECT * FROM areas ORDER BY uid")]

    def area_names(self, uids: Sequence[str]) -> dict[str, str]:
        """Get the names of the stored areas among ``uids`` by uid, in chunks of 500 parameters."""
        rows = _select_in(self.db, "SELECT uid, name FROM areas WHERE uid IN ({marks})", list(uids))
        return {r["uid"]: r["name"] or "" for r in rows}

    def remove_area(self, uid: str) -> list[str]:
        """Remove an area, its rooms, their exits and notes, all or none.

        Four set-based deletes run in one transaction, so a failure leaves the area as it
        was. Returns the uids of the removed rooms.
        """
        in_area = "SELECT uid FROM rooms WHERE area = ?"
        with self.db.transaction():
            rooms = [r["uid"] for r in self.db.select(in_area, (uid,))]
            self.db.modify(
                f"DELETE FROM exits WHERE fromuid IN ({in_area}) OR touid IN ({in_area})",
                (uid, uid),
            )
            self.db.modify(f"DELETE FROM bookmarks WHERE uid IN ({in_area})", (uid,))
            self.db.modify("DELETE FROM rooms WHERE area = ?", (uid,))
            self.db.modify("DELETE FROM areas WHERE uid = ?", (uid,))
        return rooms

    def backup(self, name: str) -> Path | None:
        """Back up the map database under ``name``; returns the zip file, None when it failed.

        This runs on the caller's thread, as the sqldb ``dbbackup`` command does.
        """
        try:
            done = self.db.backupdb(name)
        except Exception:
            logging.getLogger(__name__).exception("could not back up the map database")
            return None
        if not done:
            return None
        return self.backup_path(name)

    def backup_unique(self, stem: str) -> Path | None:
        """Back up the map database under a name no file has, ``stem`` or ``stem-N``.

        The name moves to the next counter while its zip or its ``.sqlite`` sibling
        exists, so an earlier backup is never truncated. When the backup fails, the
        partial zip and the full-size ``.sqlite`` it may leave are removed; that is safe
        only because neither file existed before the call. Returns the zip file, None
        when it failed.
        """
        name = stem
        count = 1
        while any(f.exists() for f in self._backup_files(name)):
            count += 1
            name = f"{stem}-{count}"
        path = self.backup(name)
        if path is None:
            for leftover in self._backup_files(name):
                try:
                    leftover.unlink(missing_ok=True)
                except OSError:
                    logging.getLogger(__name__).exception(
                        "could not remove the partial backup file %s", leftover
                    )
        return path

    def _backup_files(self, name: str) -> tuple[Path, Path]:
        """The zip file and the ``.sqlite`` file ``backupdb`` writes for ``name``."""
        zip_path = self.backup_path(name)
        return zip_path, zip_path.with_name(self.db.backup_template % name)

    def _scheduled_pattern(self) -> re.Pattern[str]:
        """The pattern of a scheduled backup's file name, built from the backup template."""
        before, after = (self.db.backup_template % "@@").split("@@")
        return re.compile(
            re.escape(before)
            + re.escape(SCHEDULED_BACKUP)
            + r"-([0-9]{8}-[0-9]{6})(?:-([0-9]+))?"
            + re.escape(after + ".zip")
        )

    def prune_backups(self, keep: int, newest: Path) -> list[Path]:
        """Delete the oldest scheduled backups, keeping ``keep`` of them with ``newest``.

        Only a regular file whose whole name is ``<database>_scheduled-<stamp>[-N]``
        and that is a valid zip is touched. Purge, upgrade, manual and unrelated files
        are never deleted. ``newest`` is never deleted, even when older files carry
        later stamps. Files sort by the stamp and the counter in the name, not by
        modification time. A failed delete is logged and the rest go on. Returns the
        deleted files.
        """
        if keep < 1:
            msg = f"keep must be at least 1, not {keep}"
            raise ValueError(msg)
        log = logging.getLogger(__name__)
        archive = Path(self.db.database_data_directory) / "archive"
        pattern = self._scheduled_pattern()
        found: list[tuple[tuple[str, int], Path]] = []
        try:
            entries = list(archive.iterdir())
        except OSError:
            log.exception("could not list the backups in %s", archive)
            return []
        for entry in entries:
            matched = pattern.fullmatch(entry.name)
            if matched is None or entry.name == newest.name:
                continue
            try:
                if entry.is_symlink() or not entry.is_file() or not zipfile.is_zipfile(entry):
                    continue
            except OSError:
                log.exception("could not check the backup file %s", entry)
                continue
            found.append(((matched.group(1), int(matched.group(2) or 1)), entry))
        found.sort(key=lambda item: item[0])
        surplus = found[: max(len(found) - (keep - 1), 0)]
        deleted: list[Path] = []
        for _key, entry in surplus:
            try:
                entry.unlink()
            except OSError:
                log.exception("could not delete the old backup %s", entry)
                continue
            deleted.append(entry)
        return deleted

    def backup_path(self, name: str) -> Path:
        """The zip file a backup under ``name`` is written to."""
        return (
            Path(self.db.database_data_directory)
            / "archive"
            / (self.db.backup_template % name + ".zip")
        )

    # rooms
    def upsert_room(self, room: Mapping[str, Any]) -> None:
        """Insert a room or replace the stored one."""
        self.db.modify(
            UPSERT_ROOM_SQL,
            (
                room["uid"],
                room.get("name", ""),
                room.get("area", ""),
                room.get("terrain", ""),
                room.get("x", 0),
                room.get("y", 0),
                room.get("z", 0),
                json.dumps(list(room.get("flags", []))),
                json.dumps(dict(room.get("details", {}))),
            ),
        )

    def set_room_flags(self, uid: str, flags: Iterable[str]) -> bool:
        """Set the flags of a room and nothing else. Returns True when the room exists."""
        if self.get_room(uid) is None:
            return False
        self.db.modify("UPDATE rooms SET flags = ? WHERE uid = ?", (json.dumps(list(flags)), uid))
        return True

    def get_room(self, uid: str) -> dict[str, Any] | None:
        """Get a room without its exits, or None."""
        rows = self.db.select("SELECT * FROM rooms WHERE uid = ?", (uid,))
        return _row_to_room(rows[0]) if rows else None

    def remove_room(self, uid: str) -> bool:
        """Remove a room, the exits from and to it, and its note."""
        exists = self.get_room(uid) is not None
        self.db.modify("DELETE FROM exits WHERE fromuid = ? OR touid = ?", (uid, uid))
        self.db.modify("DELETE FROM bookmarks WHERE uid = ?", (uid,))
        self.db.modify("DELETE FROM rooms WHERE uid = ?", (uid,))
        return exists

    def list_rooms(
        self,
        name: str | None = None,
        area: str | None = None,
        flag: str | None = None,
        limit: int | None = None,
        exact: bool = False,
    ) -> list[dict[str, Any]]:
        """List rooms by case-insensitive name part, area and flag.

        With ``exact`` the name must equal the whole room name, ignoring ASCII case.
        """
        clauses: list[str] = []
        params: list[Any] = []
        if name and exact:
            clauses.append("name = ? COLLATE NOCASE")
            params.append(name)
        elif name:
            clauses.append("name LIKE ? ESCAPE '\\'")
            params.append(f"%{_like(name)}%")
        if area:
            clauses.append("area = ?")
            params.append(area)
        sql = "SELECT * FROM rooms"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY uid"
        rooms = [_row_to_room(r) for r in self.db.select(sql, params)]
        if flag:
            rooms = [r for r in rooms if flag in r["flags"]]
        return rooms[:limit] if limit is not None else rooms

    def get_rooms(self, uids: Sequence[str]) -> dict[str, dict[str, Any]]:
        """Get the stored rooms among ``uids`` by uid, in chunks of 500 parameters."""
        rows = _select_in(self.db, "SELECT * FROM rooms WHERE uid IN ({marks})", list(uids))
        return {r["uid"]: _row_to_room(r) for r in rows}

    def area_counts(self) -> list[dict[str, Any]]:
        """List the areas, plus any area only rooms name, with room and unexplored counts.

        Each item has ``uid``, ``name``, ``rooms`` and ``unexplored`` (the rooms with an
        unexplored exit), ordered by uid. Rooms without an area are not counted.
        """
        names = {a["uid"]: a["name"] or "" for a in self.list_areas()}
        rooms = {
            r["area"]: r["total"]
            for r in self.db.select("SELECT area, COUNT(*) AS total FROM rooms GROUP BY area")
        }
        unexplored = {
            r["area"]: r["total"]
            for r in self.db.select(
                "SELECT area, COUNT(*) AS total FROM rooms "
                "WHERE uid IN (SELECT fromuid FROM exits WHERE touid = ?) GROUP BY area",
                (UNKNOWN_UID,),
            )
        }
        uids = sorted({*names, *rooms} - {""})
        return [
            {
                "uid": uid,
                "name": names.get(uid, ""),
                "rooms": rooms.get(uid, 0),
                "unexplored": unexplored.get(uid, 0),
            }
            for uid in uids
        ]

    def search_rooms(
        self,
        name: str = "",
        *,
        filters: Mapping[str, str] | None = None,
        sort: str | None = None,
        descending: bool = False,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[dict[str, Any]], int]:
        """Search rooms by a case-insensitive name part, with column filters, sort and paging.

        ``filters`` maps a column (uid, name, area or terrain) to a case-insensitive part; an
        unknown column is ignored. ``sort`` is one of those columns (else uid), ties by uid.
        The sql text is built from fixed fragments, every value is bound, and ``%``, ``_``
        and the escape character in a part are matched literally. Returns the page of
        rooms and the number of rooms that match in all.
        """
        clauses: list[str] = []
        params: list[Any] = []
        if name:
            clauses.append("name LIKE ? ESCAPE '\\'")
            params.append(f"%{_like(name)}%")
        for column, part in (filters or {}).items():
            if column in SEARCH_COLUMNS and part:
                clauses.append(f"{SEARCH_COLUMNS[column]} LIKE ? ESCAPE '\\'")
                params.append(f"%{_like(part)}%")
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        total_rows = self.db.select("SELECT COUNT(*) AS total FROM rooms" + where, params)
        order_column = SEARCH_COLUMNS.get(sort or "", "uid")
        order = f" ORDER BY {order_column} {'DESC' if descending else 'ASC'}, uid ASC"
        rows = self.db.select(
            "SELECT * FROM rooms" + where + order + " LIMIT ? OFFSET ?", [*params, limit, offset]
        )
        return [_row_to_room(r) for r in rows], int(total_rows[0]["total"])

    def unexplored(self, area: str | None = None) -> list[dict[str, Any]]:
        """List rooms that have an exit to an unexplored room."""
        sql = "SELECT * FROM rooms WHERE uid IN (SELECT fromuid FROM exits WHERE touid = ?)"
        params: list[Any] = [UNKNOWN_UID]
        if area:
            sql += " AND area = ?"
            params.append(area)
        return [_row_to_room(r) for r in self.db.select(sql + " ORDER BY uid", params)]

    def area_room_counts(self) -> list[dict[str, Any]]:
        """List the areas that have stored rooms, with ``uid``, ``name`` and ``rooms``.

        Ordered by name (the uid when it has none). The name is empty for an area only rooms name.
        """
        names = {a["uid"]: a["name"] or "" for a in self.list_areas()}
        found = [
            {"uid": r["area"], "name": names.get(r["area"], ""), "rooms": r["total"]}
            for r in self.db.select(
                "SELECT area, COUNT(*) AS total FROM rooms WHERE area != '' GROUP BY area"
            )
        ]
        return sorted(found, key=lambda a: ((a["name"] or a["uid"]).lower(), a["uid"]))

    def unmapped_exits(self) -> list[dict[str, Any]]:
        """List the exits whose destination is not a stored room and is not unexplored.

        Only exits from stored rooms count, so the exits from ``*`` and ``**`` are left out.
        Each item has ``uid``, ``name`` and ``area`` of the room, and ``dir`` and ``touid``.
        """
        rows = self.db.select(
            "SELECT r.uid AS uid, r.name AS name, r.area AS area, e.dir AS dir, "
            "e.touid AS touid FROM exits e JOIN rooms r ON r.uid = e.fromuid "
            "WHERE e.touid != ? AND e.touid NOT IN (SELECT uid FROM rooms) "
            "ORDER BY r.area, r.uid, e.dir",
            (UNKNOWN_UID,),
        )
        return [dict(r) for r in rows]

    # exits
    def upsert_exit(self, exit_: Exit, *, keep_details: bool = False) -> Exit:
        """Add or update an exit and return the stored one.

        An unexplored touid never overwrites a known one. With ``keep_details`` an
        existing exit keeps its stored cost and requirement and only its touid is
        updated; a new exit still gets the given values.
        """
        self.db.modify(
            UPSERT_EXIT_KEEP_SQL if keep_details else UPSERT_EXIT_SQL,
            (
                exit_.fromuid,
                exit_.dir,
                exit_.touid,
                exit_.cost,
                json.dumps(exit_.requirement) if exit_.requirement is not None else None,
            ),
        )
        stored = self.get_exit(exit_.fromuid, exit_.dir)
        assert stored is not None  # just written
        return stored

    def get_exit(self, fromuid: str, direction: str) -> Exit | None:
        """Get one exit or None."""
        rows = self.db.select(
            "SELECT * FROM exits WHERE fromuid = ? AND dir = ?", (fromuid, direction)
        )
        return _row_to_exit(rows[0]) if rows else None

    def remove_exit(self, fromuid: str, direction: str) -> bool:
        """Remove an exit. Returns True when it existed."""
        existed = self.get_exit(fromuid, direction) is not None
        self.db.modify("DELETE FROM exits WHERE fromuid = ? AND dir = ?", (fromuid, direction))
        return existed

    def remove_exits_to(self, fromuid: str, touid: str) -> list[Exit]:
        """Remove every exit from one room to another and return them, sorted by direction."""
        with self.db.transaction():
            rows = self.db.select(
                "SELECT * FROM exits WHERE fromuid = ? AND touid = ? ORDER BY dir",
                (fromuid, touid),
            )
            self.db.modify("DELETE FROM exits WHERE fromuid = ? AND touid = ?", (fromuid, touid))
        return [_row_to_exit(r) for r in rows]

    def rename_exit(self, fromuid: str, old: str, new: str) -> Exit | None:
        """Change the direction of an exit and keep everything else.

        Returns the renamed exit, None when there is no exit ``old`` or ``new`` is taken.
        """
        if self.get_exit(fromuid, old) is None or self.get_exit(fromuid, new) is not None:
            return None
        self.db.modify(
            "UPDATE exits SET dir = ? WHERE fromuid = ? AND dir = ?", (new, fromuid, old)
        )
        return self.get_exit(fromuid, new)

    def exits_from(self, fromuid: str) -> list[Exit]:
        """List the exits stored for a room or ``*``/``**``."""
        rows = self.db.select("SELECT * FROM exits WHERE fromuid = ? ORDER BY dir", (fromuid,))
        return [_row_to_exit(r) for r in rows]

    # notes
    def set_note(self, uid: str, text: str) -> None:
        """Set the note of a room."""
        self.db.modify("INSERT OR REPLACE INTO bookmarks(uid, notes) VALUES(?, ?)", (uid, text))

    def get_note(self, uid: str) -> str | None:
        """Get the note of a room, or None."""
        rows = self.db.select("SELECT notes FROM bookmarks WHERE uid = ?", (uid,))
        return rows[0]["notes"] if rows else None

    def get_notes(self, uids: Sequence[str]) -> dict[str, str]:
        """Get the notes of the rooms among ``uids`` by uid, in chunks of 500 parameters."""
        rows = _select_in(
            self.db, "SELECT uid, notes FROM bookmarks WHERE uid IN ({marks})", list(uids)
        )
        return {r["uid"]: r["notes"] for r in rows if r["notes"] is not None}

    def remove_note(self, uid: str) -> bool:
        """Remove a note. Returns True when it existed."""
        existed = self.get_note(uid) is not None
        self.db.modify("DELETE FROM bookmarks WHERE uid = ?", (uid,))
        return existed

    # batches
    def write_batch(
        self,
        areas: Iterable[Any] | None,
        rooms: Iterable[Any] | None,
        exits: Iterable[Any] | None,
        notes: Mapping[Any, Any] | None,
        overwrite: bool,
    ) -> BatchResult:
        """Write areas, rooms, exits and notes in one transaction.

        The stored rows are read once per table, merged in Python in the order areas,
        rooms with their embedded exits, exits, notes, and only the changed rows are
        written. Bad items are skipped and counted. Raises ``sqlite3.Error`` with
        nothing written when a statement fails.
        """
        result = BatchResult()
        raw_rooms = list(rooms or ())
        room_items = [normalize_room(r) for r in raw_rooms]
        area_rows: dict[str, tuple[Any, ...]] = {}
        given_areas: dict[str, tuple[str, str, str]] = {}
        for area in areas or ():
            uid = area.get("uid") if isinstance(area, Mapping) else None
            if not isinstance(uid, str) or not uid:
                result.skipped += 1
                continue
            area_row = (
                area.get("name", ""),
                json.dumps(list(area.get("flags", ()))),
                json.dumps(dict(area.get("details") or {})),
            )
            if overwrite or uid not in given_areas:
                given_areas[uid] = area_row
        note_items = {str(uid): text for uid, text in (notes or {}).items()}
        room_uids = [r["uid"] for r in room_items if r is not None]
        with self.db.transaction():
            stored_areas = {
                r["uid"]
                for r in _select_in(
                    self.db, "SELECT uid FROM areas WHERE uid IN ({marks})", list(given_areas)
                )
            }
            for uid, area_row in given_areas.items():
                if overwrite or uid not in stored_areas:
                    area_rows[uid] = (uid, *area_row)
            result.areas = len(area_rows)

            wanted = list(dict.fromkeys([*room_uids, *note_items]))
            current_rooms = {
                r["uid"]: _row_to_room(r)
                for r in _select_in(self.db, "SELECT * FROM rooms WHERE uid IN ({marks})", wanted)
            }
            written_rooms: dict[str, dict[str, Any]] = {}
            new_rooms: set[str] = set()
            current_exits: dict[tuple[str, str], Exit] = {}
            written_exits: dict[tuple[str, str], Exit] = {}
            exit_items: list[Any] = []
            embedded: list[bool] = []
            result.skipped += sum(1 for r in room_items if r is None)
            for raw, room in zip(raw_rooms, room_items, strict=True):
                if room is None:
                    continue
                uid = room["uid"]
                merged = merge_room(current_rooms.get(uid), room, overwrite)
                if merged is not None:
                    if uid not in current_rooms:
                        new_rooms.add(uid)
                    current_rooms[uid] = merged
                    written_rooms[uid] = merged
                for direction, touid in (raw.get("exits") or {}).items():
                    exit_items.append({"fromuid": uid, "dir": str(direction), "touid": str(touid)})
                    embedded.append(True)
            explicit = list(exits or ())
            exit_items.extend(explicit)
            embedded.extend(False for _ in explicit)

            parsed: list[Exit | None] = []
            for item in exit_items:
                parsed.append(self._parse_exit(item))
            result.skipped += sum(1 for p in parsed if p is None)
            from_uids = list(dict.fromkeys(p.fromuid for p in parsed if p is not None))
            for row in _select_in(
                self.db, "SELECT * FROM exits WHERE fromuid IN ({marks})", from_uids
            ):
                current_exits[(row["fromuid"], row["dir"])] = _row_to_exit(row)
            stored_exit_keys = set(current_exits)
            for given, is_embedded in zip(parsed, embedded, strict=True):
                if given is None:
                    continue
                key = (given.fromuid, given.dir)
                exit_merged = merge_exit(
                    current_exits.get(key), given, overwrite, keep_details=is_embedded
                )
                if exit_merged is not None:
                    current_exits[key] = exit_merged
                    written_exits[key] = exit_merged

            note_uids = [u for u in note_items if u in current_rooms]
            result.skipped += len(note_items) - len(note_uids)
            stored_notes = {
                r["uid"]: r["notes"]
                for r in _select_in(
                    self.db, "SELECT uid, notes FROM bookmarks WHERE uid IN ({marks})", note_uids
                )
            }
            note_rows: list[tuple[str, str]] = []
            for uid in note_uids:
                text = note_items[uid]
                if not isinstance(text, str):
                    result.skipped += 1
                elif stored_notes.get(uid) == text or (not overwrite and stored_notes.get(uid)):
                    continue
                else:
                    note_rows.append((uid, text))

            self.db.modifymany(
                "INSERT OR REPLACE INTO areas(uid, name, flags, details) VALUES(?, ?, ?, ?)",
                list(area_rows.values()),
            )
            self.db.modifymany(
                UPSERT_ROOM_SQL,
                [
                    (
                        r["uid"],
                        r["name"],
                        r["area"],
                        r["terrain"],
                        r["x"],
                        r["y"],
                        r["z"],
                        json.dumps(r["flags"]),
                        json.dumps(r["details"]),
                    )
                    for r in written_rooms.values()
                ],
            )
            self.db.modifymany(
                UPSERT_EXIT_SQL,
                [
                    (
                        e.fromuid,
                        e.dir,
                        e.touid,
                        e.cost,
                        json.dumps(e.requirement) if e.requirement is not None else None,
                    )
                    for e in written_exits.values()
                ],
            )
            self.db.modifymany(
                "INSERT OR REPLACE INTO bookmarks(uid, notes) VALUES(?, ?)", note_rows
            )
        result.rooms = len(written_rooms)
        result.new_rooms = len(new_rooms)
        result.exits = len(written_exits)
        result.new_exits = len(written_exits.keys() - stored_exit_keys)
        result.notes = len(note_rows)
        result.room_flags = {uid: r["flags"] for uid, r in written_rooms.items()}
        result.written_exits = list(written_exits.values())
        return result

    @staticmethod
    def _parse_exit(item: Any) -> Exit | None:
        """Build an Exit from a batch item, or None when it is invalid."""
        if not isinstance(item, Mapping):
            return None
        fromuid = item.get("fromuid")
        direction = item.get("dir")
        cost = item.get("cost", 1)
        requirement = item.get("requirement")
        if not isinstance(direction, str) or exit_problem(fromuid, direction, cost, requirement):
            return None
        return Exit(str(fromuid), direction, str(item.get("touid", UNKNOWN_UID)), cost, requirement)

    def load_graph(self) -> MapGraph:
        """Build the graph from the database."""
        graph = MapGraph()
        for row in self.db.select("SELECT uid, flags FROM rooms"):
            graph.set_room(row["uid"], json.loads(row["flags"] or "[]"))
        for row in self.db.select("SELECT * FROM exits"):
            graph.set_exit(_row_to_exit(row))
        return graph
