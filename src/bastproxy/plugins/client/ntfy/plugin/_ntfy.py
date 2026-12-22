# Project: bastproxy
# Filename: plugins/client/ntfy/_ntfy.py
#
# File Description: a plugin that delivers notifications to an ntfy server
#
# By: Bast
"""Deliver notifications to an ntfy topic (ADR-0037, issue #591)."""

# Standard Library
import asyncio
import logging
from urllib.parse import urlsplit

# Project
from bastproxy.libs.context import get_output_client
from bastproxy.libs.logger import log_to
from bastproxy.libs.net.ntfy import (
    DEFAULT_NTFY_SERVER,
    publish_ntfy,
    validate_ntfy_server,
    validate_ntfy_topic,
)
from bastproxy.libs.records import NetworkData, SendDataDirectlyToClient
from bastproxy.libs.validators import int_range
from bastproxy.plugins._baseplugin import BasePlugin, RegisterPluginHook
from bastproxy.plugins.core.commands import AddParser, CommandResult

DEFAULT_PRIORITY = 3


class NtfyPlugin(BasePlugin):
    """a plugin that delivers notifications to an ntfy server."""

    @RegisterPluginHook("__init__")
    def _phook_init_plugin(self) -> None:
        """Initialize the instance."""
        # the blocking publish function, replaceable by tests
        self.publish = publish_ntfy
        self.test_busy = False

    @RegisterPluginHook("after_load", priority=50)
    def _phook_initialize(self) -> None:
        """Add the settings, then register as a notification backend."""
        add = self.api("plugins.core.settings:setting.add")
        add(
            self.plugin_id,
            "server",
            DEFAULT_NTFY_SERVER,
            str,
            "the ntfy server URL",
            validator=validate_ntfy_server,
        )
        add(
            self.plugin_id,
            "topic",
            "",
            str,
            "the ntfy topic to publish to; on a public server such as ntfy.sh the topic "
            "name is the only protection, so pick one nobody can guess",
            validator=validate_ntfy_topic,
            secret=True,
        )
        add(
            self.plugin_id,
            "token",
            "",
            str,
            "an ntfy access token sent as a Bearer header; empty sends none",
            secret=True,
        )
        add(
            self.plugin_id,
            "priority",
            DEFAULT_PRIORITY,
            int,
            "the priority of a notification that has none, 1 (min) to 5 (max)",
            validator=int_range(1, 5, label="priority"),
        )
        self.api("plugins.core.notify:backend.register")(self.plugin_id, self._send)

    def _setting(self, name: str) -> str | int:
        """Get one of this plugin's settings."""
        value: str | int = self.api("plugins.core.settings:setting.get")(self.plugin_id, name)
        return value

    def _send(self, title: str, message: str, priority: int | None, tags: list[str]) -> None:
        """Publish one notification; blocking, so notify runs it in a worker thread."""
        self.publish(
            str(self._setting("server")),
            str(self._setting("topic")),
            title,
            message,
            int(self._setting("priority")) if priority is None else priority,
            tags,
            str(self._setting("token")),
        )

    @AddParser(description="send a test notification and report whether the server took it")
    def _command_test(self) -> CommandResult:
        """Send a test notification, telling the client the result when it finishes."""
        if not self._setting("topic"):
            command = self.api("plugins.core.commands:command.format")(self.plugin_id, "set topic")
            return CommandResult(False, [f"The topic setting is not set: {command} <name>"])
        if self.test_busy:
            return CommandResult(False, ["A test notification is already being sent"])
        self.test_busy = True
        client = get_output_client()
        host = urlsplit(str(self._setting("server"))).netloc
        self.api("libs.asynch:task.add")(self._test_task(client), f"{self.plugin_id}:test")
        return CommandResult(True, [f"Sending a test notification to {host} ..."])

    async def _test_task(self, client: str | None) -> None:
        """Publish off the event loop, then tell the client the result."""
        try:
            try:
                await asyncio.to_thread(
                    self._send, "bastproxy", "This is a test notification", None, ["bell"]
                )
            except Exception as exc:
                log_to([self.plugin_id], logging.WARNING, "ntfy test failed: %s", exc)
                text = f"ntfy test failed: {exc}"
            else:
                text = "ntfy test notification sent"
        finally:
            self.test_busy = False
        if client is None or self.api.shutdown:
            return
        SendDataDirectlyToClient(
            NetworkData([text], owner_id=f"{self.plugin_id}:_test_task"), clients=[client]
        )()
