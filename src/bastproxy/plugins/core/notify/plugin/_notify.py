# Project: bastproxy
# Filename: plugins/core/notify/_notify.py
#
# File Description: a plugin that routes notifications to the registered backends
#
# By: Bast
"""Route a notification to the backends that registered (ADR-0037, issue #591)."""

# Standard Library
import asyncio
import logging
from collections.abc import Callable
from typing import Any

# Project
from bastproxy.libs.api import AddAPI
from bastproxy.libs.logger import log_to
from bastproxy.plugins._baseplugin import BasePlugin, RegisterPluginHook
from bastproxy.plugins.core.commands import AddParser, CommandResult
from bastproxy.plugins.core.events import RegisterToEvent

MIN_PRIORITY = 1
MAX_PRIORITY = 5

Backend = Callable[[str, str, int | None, list[str]], None]


class NotifyPlugin(BasePlugin):
    """a plugin that sends a notification through every registered backend."""

    @RegisterPluginHook("__init__")
    def _phook_init_plugin(self) -> None:
        """Initialize the instance."""
        self.reload_dependents_f = True
        # owner plugin id -> blocking send(title, message, priority, tags)
        self.backends: dict[str, Backend] = {}

    @AddAPI("backend.register", description="register a function that delivers notifications")
    def _api_backend_register(self, owner_id: str, send: Any) -> None:
        """Register a notification backend, replacing the one the owner had.

        @Yowner_id@w   = the plugin id
        @Ysend@w       = ``send(title, message, priority, tags)``, a blocking function; notify
                         runs it in a worker thread. ``priority`` is 1 to 5 or None when the
                         caller gave none. It raises to report a failure; notify logs that.
        """
        if not callable(send):
            log_to([self.plugin_id], logging.ERROR, "backend of %s is not callable", owner_id)
            return
        self.backends[owner_id] = send

    @AddAPI("backend.unregister", description="remove the backend of an owner")
    def _api_backend_unregister(self, owner_id: str) -> None:
        """Remove the backend of an owner."""
        self.backends.pop(owner_id, None)

    @AddAPI("backend.list", description="list the owners that have a backend")
    def _api_backend_list(self) -> list[str]:
        """Return the plugin ids that have a backend registered."""
        return list(self.backends)

    @RegisterToEvent(event_name="ev_plugin_unloaded")
    def _eventcb_plugin_unloaded(self) -> None:
        """A plugin was unloaded, drop its backend."""
        if event_record := self.api("plugins.core.events:event.current.record.get")():
            self.backends.pop(event_record["plugin_id"], None)

    @AddAPI("notify.send", description="send a notification through the registered backends")
    def _api_notify_send(
        self,
        title: str,
        message: str,
        priority: int | None = None,
        tags: Any = None,
    ) -> int:
        """Hand a notification to every backend, never raising to the caller.

        @Ytitle@w      = the notification title
        @Ymessage@w    = the notification text
        @Ypriority@w   = 1 (min) to 5 (max), or None for each backend's own default
        @Ytags@w       = a list of tag words

        Each backend runs in its own task and thread. This function returns how many backends
        it handed the notification to; a backend that fails is logged, not raised. A bad
        priority or tags value is logged and dropped.
        """
        title = str(title)
        message = str(message)
        if priority is not None and (
            isinstance(priority, bool)
            or not isinstance(priority, int)
            or not MIN_PRIORITY <= priority <= MAX_PRIORITY
        ):
            log_to(
                [self.plugin_id],
                logging.WARNING,
                "notify.send: priority must be %s to %s, ignoring it",
                MIN_PRIORITY,
                MAX_PRIORITY,
            )
            priority = None
        clean_tags: list[str] = []
        if tags is not None:
            if isinstance(tags, (list, tuple)):
                clean_tags = [t.strip() for t in tags if isinstance(t, str) and t.strip()]
            else:
                log_to(
                    [self.plugin_id], logging.WARNING, "notify.send: tags must be a list, ignoring"
                )
        if not self.backends:
            log_to([self.plugin_id], logging.WARNING, "notify.send: no backend is registered")
            return 0
        handed = 0
        for owner, send in list(self.backends.items()):
            try:
                self.api("libs.asynch:task.add")(
                    self._deliver(owner, send, title, message, priority, clean_tags),
                    f"{self.plugin_id}:deliver:{owner}",
                )
                handed += 1
            except Exception as exc:
                log_to(
                    [self.plugin_id],
                    logging.WARNING,
                    "notify.send: could not start the backend of %s: %s",
                    owner,
                    exc,
                )
        log_to([self.plugin_id], logging.DEBUG, "notify.send: handed to %s backends", handed)
        return handed

    async def _deliver(
        self,
        owner: str,
        send: Backend,
        title: str,
        message: str,
        priority: int | None,
        tags: list[str],
    ) -> None:
        """Run one backend off the event loop; log a failure without a traceback."""
        try:
            await asyncio.to_thread(send, title, message, priority, tags)
        except Exception as exc:
            log_to(
                [self.plugin_id],
                logging.WARNING,
                "notification backend %s failed: %s",
                owner,
                exc,
            )

    @AddParser(description="list the plugins that deliver notifications")
    def _command_backends(self) -> CommandResult:
        """List the registered backends."""
        if not self.backends:
            return CommandResult(True, ["No notification backend is registered"])
        lines: list[Any] = ["Notification backends:", *(f"  {owner}" for owner in self.backends)]
        return CommandResult(True, lines)
