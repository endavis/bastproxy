# Project: bastproxy
# Filename: plugins/client/mapper/libs/_runs.py
#
# File Description: what counts as a new run, for the ``run`` data provider
#
# By: Bast
"""Decides what counts as a new run (ADR-0021, #1224).

A run is one stretch of running: the mapper sending a path, or the game reporting that the
character started running. The two can describe the same movement, so a game report that
follows a mapper run is absorbed. This module imports nothing from bastproxy.
"""

from uuid import uuid4


class Runs:
    """The id of the newest run and the game reports that may be part of it."""

    def __init__(self) -> None:
        """Initialize with no run yet."""
        self.id: str | None = None
        self._running: set[str] = set()
        # True from a mapper run until the first game report after it
        self._unseen = False

    def started(self) -> None:
        """The mapper started a run: it gets a new id, and the game's report of it is absorbed."""
        self.id = uuid4().hex
        self._unseen = True

    def set_running(self, owner_id: str, running: bool, *, moving: bool) -> bool:
        """Take a game report; return True when it is a new run.

        A start counts when no owner was running. It is absorbed, and not counted, when it is
        the first report after a mapper run and the mapper is still moving the character.
        """
        if not running:
            self._running.discard(owner_id)
            return False
        was_idle = not self._running
        self._running.add(owner_id)
        if not was_idle:
            return False
        absorbed = self._unseen and moving
        self._unseen = False
        if absorbed:
            return False
        self.id = uuid4().hex
        return True

    def drop(self, owner_id: str) -> None:
        """Forget an owner's report, for example when its plugin unloads; reports nothing."""
        self._running.discard(owner_id)

    def clear_running(self) -> None:
        """Forget every game report, for example on a MUD disconnect; reports nothing."""
        self._running.clear()

    def as_dict(self) -> dict[str, str] | None:
        """Return ``{"id": ...}``, or None before the first run."""
        if self.id is None:
            return None
        return {"id": self.id}
