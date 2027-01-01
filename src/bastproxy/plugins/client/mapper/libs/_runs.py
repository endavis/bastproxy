# Project: bastproxy
# Filename: plugins/client/mapper/libs/_runs.py
#
# File Description: what counts as a new run, for the ``run`` data provider
#
# By: Bast
"""Decides what counts as a new run (ADR-0021, #1224, #1226).

A run is the mapper sending a path, or the game reporting that the character started running.
The two can describe the same movement, so a game report that follows a mapper run is absorbed.

A goto or a walk is one run. When a game plugin has registered that it reports the end of each
goto, every running report between the goto's start and that end belongs to the goto. A walk
needs no report, because the mapper knows when it is done; while one is under way, later running
reports belong to it when such a plugin is registered. Without a registered plugin, each later
stretch of running counts as a run. This module imports nothing from bastproxy.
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
        # plugins that report the end of every goto
        self._reporters: set[str] = set()
        # walk_id of the goto whose end is awaited
        self._goto: int | None = None
        # the last end that matched no awaited goto; it may be the goto being built right now
        self._ended: int | None = None
        # the newest mapper run is a walk
        self._walk = False

    def register(self, owner_id: str) -> None:
        """A plugin reports the end of every goto sent from now on."""
        self._reporters.add(owner_id)

    def unregister(self, owner_id: str) -> None:
        """A plugin no longer reports ends; a wait for its report ends."""
        if owner_id in self._reporters:
            self._reporters.discard(owner_id)
            if self._goto is not None:
                self._unseen = False
            self.stopped()

    def started(self, goto: int | None = None) -> None:
        """The mapper started a run: it gets a new id, and the game's report of it is absorbed.

        ``goto`` is the ``walk_id`` of a goto, None for a walk. A goto waits for its end when a
        plugin is registered, unless that end already came.
        """
        self.id = uuid4().hex
        ended = goto is not None and goto == self._ended
        self._unseen = not ended
        self._goto = goto if self._reporters and not ended else None
        self._walk = goto is None

    def finished(self, owner_id: str, walk_id: int) -> bool:
        """A registered plugin reports the end of a goto; return True when it ended the wait."""
        if owner_id not in self._reporters:
            return False
        if self._goto is None or walk_id != self._goto:
            self._ended = walk_id
            return False
        self.stopped()
        self._unseen = False
        return True

    def stopped(self) -> None:
        """Stop waiting for the end of a goto."""
        self._goto = None

    @property
    def running(self) -> bool:
        """True while any owner reports running."""
        return bool(self._running)

    def _under_way(self, walking: bool) -> bool:
        """True while running reports belong to the goto or walk that is under way."""
        return self._goto is not None or (bool(self._reporters) and self._walk and walking)

    def set_running(
        self, owner_id: str, running: bool, *, moving: bool, walking: bool = False
    ) -> bool:
        """Take a game report; return True when it is a new run.

        A start counts when no owner was running. It is absorbed, and not counted, when it is
        the first report after a mapper run and the mapper is still moving the character, or
        when a goto is waiting for its end, or a walk is under way and a plugin is registered.
        """
        if not running:
            self._running.discard(owner_id)
            return False
        was_idle = not self._running
        self._running.add(owner_id)
        if not was_idle:
            return False
        absorbed = (self._unseen and moving) or self._under_way(walking)
        self._unseen = False
        if absorbed:
            return False
        self.id = uuid4().hex
        return True

    def drop(self, owner_id: str) -> None:
        """Forget an owner's report, for example when its plugin unloads; reports nothing."""
        self._running.discard(owner_id)
        self.unregister(owner_id)

    def clear_running(self) -> None:
        """Forget every game report, for example on a MUD disconnect; reports nothing."""
        self._running.clear()
        self.stopped()

    def as_dict(self) -> dict[str, str] | None:
        """Return ``{"id": ...}``, or None before the first run."""
        if self.id is None:
            return None
        return {"id": self.id}
