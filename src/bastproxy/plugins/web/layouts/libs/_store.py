# Project: bastproxy
# Filename: plugins/web/layouts/libs/_store.py
#
# File Description: the layout file
#
# By: Bast
"""The layout store: named layouts and the default one, kept in one file."""

# Standard Library
import contextlib
import json
import os
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from bastproxy.libs.logger import get_logger

LOGGER_NAME = "plugins.web.layouts"
FILE_VERSION = 1
MAX_LAYOUTS = 50
MAX_NAME_LENGTH = 64
MAX_LAYOUT_DEPTH = 100


class LayoutError(Exception):
    """A refused operation; ``code`` is what the client gets."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def layout_depth(value: Any) -> int:
    """The nesting depth of a layout, counted without recursion.

    The top-level object is depth 1 and every dict or list inside another adds one, so
    ``{"a": {"b": []}}`` is depth 3. Scalars add nothing, and an empty dict or list still counts.
    """
    deepest = 0
    pending: list[tuple[Any, int]] = [(value, 1)]
    while pending:
        node, depth = pending.pop()
        if isinstance(node, dict):
            children = list(node.values())
        elif isinstance(node, list):
            children = node
        else:
            continue
        deepest = max(deepest, depth)
        pending.extend((child, depth + 1) for child in children)
    return deepest


def check_name(name: Any) -> str:
    """Return a valid layout name, or raise ``LayoutError`` with ``bad_name``.

    A name is 1 to ``MAX_NAME_LENGTH`` printable characters with no space at either end.
    """
    if (
        not isinstance(name, str)
        or not 0 < len(name) <= MAX_NAME_LENGTH
        or not name.isprintable()
        or name != name.strip()
    ):
        msg = (
            f"a layout name is 1 to {MAX_NAME_LENGTH} printable characters "
            "with no space at either end"
        )
        raise LayoutError("bad_name", msg)
    return name


class LayoutStore:
    """Named layouts and the default, written to ``path`` after every change."""

    def __init__(self, path: Path, clock: Callable[[], float] = time.time) -> None:
        self._path = path
        self._clock = clock
        self._layouts: dict[str, dict[str, Any]] = {}
        self.default: str | None = None
        self._load()

    def _load(self) -> None:
        """Read the file; one that cannot be read as a layout file is set aside."""
        log = get_logger(LOGGER_NAME)
        try:
            raw = self._path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return
        except (OSError, UnicodeDecodeError):
            log.error("could not read %s; starting empty", self._path, exc_info=True)
            self._set_aside()
            return
        try:
            data = json.loads(raw)
            layouts = self._parse(data)
        except (ValueError, RecursionError):
            log.error("%s is not a valid layout file; starting empty", self._path)
            self._set_aside()
            return
        self._layouts = layouts
        default = data.get("default")
        self.default = default if default in layouts else None

    @staticmethod
    def _parse(data: Any) -> dict[str, dict[str, Any]]:
        """The layouts of a loaded file; raises ValueError for any other shape."""
        if (
            not isinstance(data, dict)
            or data.get("version") != FILE_VERSION
            or not isinstance(data.get("layouts"), dict)
        ):
            msg = "unknown layout file format"
            raise ValueError(msg)
        found: dict[str, dict[str, Any]] = {}
        for name, entry in data["layouts"].items():
            updated = entry.get("updated") if isinstance(entry, dict) else None
            if (
                not isinstance(entry, dict)
                or not isinstance(entry.get("layout"), dict)
                or isinstance(updated, bool)
                or not isinstance(updated, int | float)
            ):
                msg = f"bad layout entry {name!r}"
                raise ValueError(msg)
            if layout_depth(entry["layout"]) > MAX_LAYOUT_DEPTH:
                msg = f"layout {name!r} is nested deeper than {MAX_LAYOUT_DEPTH}"
                raise ValueError(msg)
            found[name] = {"layout": entry["layout"], "updated": updated}
        return found

    def _set_aside(self) -> None:
        """Rename the unreadable file to ``<name>.corrupt`` so it is kept and not overwritten."""
        target = self._path.with_name(self._path.name + ".corrupt")
        try:
            os.replace(self._path, target)
        except OSError:
            get_logger(LOGGER_NAME).error("could not move %s aside", self._path, exc_info=True)

    def _write(self) -> None:
        """Write the file atomically with owner-only permissions; raises OSError on failure."""
        document = {
            "version": FILE_VERSION,
            "default": self.default,
            "layouts": self._layouts,
        }
        temp = self._path.with_name(self._path.name + ".tmp")
        try:
            # dumps, not dump: it uses the C encoder, which copes with deeper nesting
            text = json.dumps(document, allow_nan=False)
            self._path.parent.mkdir(parents=True, exist_ok=True)
            # created 0600 and set to 0600 before any data is written
            descriptor = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            if hasattr(os, "fchmod"):
                os.fchmod(descriptor, 0o600)
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                handle.write(text)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp, self._path)
        except (OSError, ValueError, RecursionError) as err:
            with contextlib.suppress(OSError):
                temp.unlink(missing_ok=True)
            if isinstance(err, OSError):
                raise
            raise OSError(str(err)) from err

    def _commit(self, change: Callable[[], None]) -> None:
        """Apply a change to memory and save it; on a failed save, undo it and re-raise."""
        layouts, default = dict(self._layouts), self.default
        change()
        try:
            self._write()
        except OSError:
            self._layouts, self.default = layouts, default
            raise

    def names(self) -> list[dict[str, Any]]:
        """Every layout as ``name``, ``updated`` and ``default``, sorted by name."""
        return [
            {"name": name, "updated": entry["updated"], "default": name == self.default}
            for name, entry in sorted(self._layouts.items())
        ]

    def get(self, name: str) -> dict[str, Any]:
        """The ``layout`` and ``updated`` of a layout; raises ``unknown_layout``."""
        entry = self._layouts.get(name)
        if entry is None:
            raise LayoutError("unknown_layout", f"there is no layout named {name!r}")
        return {"layout": entry["layout"], "updated": entry["updated"]}

    def save(self, name: str, layout: dict[str, Any]) -> float:
        """Store a layout, replacing one of the same name; return the time it was stored."""
        if name not in self._layouts and len(self._layouts) >= MAX_LAYOUTS:
            raise LayoutError(
                "too_many_layouts", f"at most {MAX_LAYOUTS} layouts can be stored; delete one"
            )
        now = self._clock()
        self._commit(lambda: self._layouts.update({name: {"layout": layout, "updated": now}}))
        return now

    def rename(self, name: str, new_name: str) -> None:
        """Rename a layout, keeping its place as the default."""
        if name not in self._layouts:
            raise LayoutError("unknown_layout", f"there is no layout named {name!r}")
        if new_name == name:
            return
        if new_name in self._layouts:
            raise LayoutError("name_taken", f"there is already a layout named {new_name!r}")

        def change() -> None:
            self._layouts = {
                (new_name if key == name else key): value for key, value in self._layouts.items()
            }
            if self.default == name:
                self.default = new_name

        self._commit(change)

    def delete(self, name: str) -> None:
        """Delete a layout; the default is cleared when it was the default."""
        if name not in self._layouts:
            raise LayoutError("unknown_layout", f"there is no layout named {name!r}")

        def change() -> None:
            del self._layouts[name]
            if self.default == name:
                self.default = None

        self._commit(change)

    def set_default(self, name: str | None) -> None:
        """Make a layout the default, or with None clear the default."""
        if name is not None and name not in self._layouts:
            raise LayoutError("unknown_layout", f"there is no layout named {name!r}")
        self._commit(lambda: setattr(self, "default", name))
