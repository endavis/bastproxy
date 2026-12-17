# Project: bastproxy
# Filename: libs/stalefiles.py
#
# File Description: remember the files the proxy loaded and list those changed on disk (#1107)
#
# By: Bast
"""Track files the running proxy loaded and report the ones that changed since.

A snapshot holds ``(mtime_ns, size)`` for each imported module that has a real file and for
the data files (schemas, the served web client) the caller registers. :meth:`FileSnapshot.stale`
stats them again and lists what differs, in either direction, or is gone.

Limits: only mtime and size are compared, so an edit that keeps both is missed, and a file
that changed before the snapshot was taken is not noticed.
"""

import os
import sys
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Literal

GROUP_RESTART = "restart"
GROUP_RELOAD = "reload"
GROUP_CLIENT = "client"
GROUPS = (GROUP_RESTART, GROUP_RELOAD, GROUP_CLIENT)

PACKAGE_ROOT = Path(__file__).resolve().parents[1]

Reason = Literal["changed", "missing"]


@dataclass(frozen=True, slots=True)
class FileStamp:
    """What a file looked like when it was recorded."""

    mtime_ns: int
    size: int


@dataclass(frozen=True, slots=True)
class StaleFile:
    """A recorded file that is different on disk now.

    Attributes:
        path: The file path.
        group: ``restart``, ``reload`` or ``client``.
        reason: ``changed`` or ``missing``.
        module: The module name, or None for a data file.
        plugin_id: The plugin that a reload would pick the file up for, else None.

    """

    path: str
    group: str
    reason: Reason
    module: str | None
    plugin_id: str | None


@dataclass(slots=True)
class _Entry:
    path: Path
    stamp: FileStamp
    module: str | None
    group: str | None


def _stamp(path: Path) -> FileStamp | None:
    """Return the stamp of a file, or None when it cannot be stat'ed."""
    try:
        info = path.stat()
    except OSError:
        return None
    return FileStamp(info.st_mtime_ns, info.st_size)


def _module_path(module: ModuleType | None) -> Path | None:
    """Return the real file of a module, or None for built-in, frozen or file-less ones."""
    if module is None:
        return None
    file = getattr(module, "__file__", None)
    if not isinstance(file, str) or not file:
        return None
    spec = getattr(module, "__spec__", None)
    if getattr(spec, "origin", None) in ("built-in", "frozen"):
        return None
    return Path(os.path.abspath(file))


class FileSnapshot:
    """The files recorded at load time, compared with the disk on demand."""

    def __init__(self) -> None:
        """Start empty."""
        self._modules: dict[str, _Entry] = {}
        self._data: dict[str, _Entry] = {}

    def record_modules(
        self,
        modules: Mapping[str, ModuleType | None] | None = None,
        names: Iterable[str] | None = None,
        *,
        replace: bool = False,
    ) -> None:
        """Record module files.

        Args:
            modules: The module mapping, ``sys.modules`` when None.
            names: Only these module names, every module when None.
            replace: Record again a module that is already recorded; otherwise it is kept.

        """
        source = sys.modules if modules is None else modules
        for name in list(source) if names is None else list(names):
            if name not in source or (not replace and name in self._modules):
                continue
            path = _module_path(source[name])
            stamp = _stamp(path) if path is not None else None
            if path is None or stamp is None:
                self._modules.pop(name, None)
                continue
            self._modules[name] = _Entry(path, stamp, name, None)

    def forget_modules(self, names: Iterable[str]) -> None:
        """Stop tracking the named modules."""
        for name in names:
            self._modules.pop(name, None)

    def record_data_file(self, key: str, path: Path, group: str) -> None:
        """Record a data file under ``key``, replacing an earlier record of the key.

        A file that is not there is not recorded.
        """
        stamp = _stamp(path)
        if stamp is None:
            self._data.pop(key, None)
            return
        self._data[key] = _Entry(path, stamp, None, group)

    def forget_data_file(self, key: str) -> None:
        """Stop tracking a data file."""
        self._data.pop(key, None)

    def stale(
        self,
        reloadable: Mapping[str, str],
        modules: Mapping[str, ModuleType | None] | None = None,
    ) -> dict[str, list[StaleFile]]:
        """List the recorded files that changed on disk.

        Args:
            reloadable: Module name to plugin id for modules a plugin reload re-imports.
            modules: The module mapping, ``sys.modules`` when None. Recorded modules that
                left it are dropped and newly seen ones are recorded now.

        Returns:
            A dict with the keys ``restart``, ``reload`` and ``client``, each a list sorted
            by path.

        """
        source = sys.modules if modules is None else modules
        for name in [name for name in self._modules if name not in source]:
            del self._modules[name]
        self.record_modules(source)

        result: dict[str, list[StaleFile]] = {group: [] for group in GROUPS}
        for name, entry in self._modules.items():
            plugin_id = reloadable.get(name)
            group = GROUP_RELOAD if plugin_id is not None else GROUP_RESTART
            self._check(entry, group, plugin_id, result)
        for entry in self._data.values():
            self._check(entry, entry.group or GROUP_RESTART, None, result)
        for found in result.values():
            found.sort(key=lambda item: item.path)
        return result

    @staticmethod
    def _check(
        entry: _Entry, group: str, plugin_id: str | None, result: dict[str, list[StaleFile]]
    ) -> None:
        """Stat one entry and add it to ``result`` when it differs."""
        now = _stamp(entry.path)
        if now == entry.stamp:
            return
        reason: Reason = "missing" if now is None else "changed"
        result.setdefault(group, []).append(
            StaleFile(str(entry.path), group, reason, entry.module, plugin_id)
        )


SNAPSHOT = FileSnapshot()
