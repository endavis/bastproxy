"""Boot the real proxy, reload every bundled plugin that allows it, report as JSON (#1128).

Run by ``test_reload_every_plugin.py`` in a subprocess, never imported by a test:

    python reload_all_driver.py <result file> --port <port> --IPv4-address 127.0.0.1 --quiet

It starts the proxy the way the ``bastproxy`` script does, with every bundled plugin loaded
and no MUD. Once the proxy is ready it runs one task on the proxy's event loop. That task
reloads each plugin in turn and, after each reload, runs one command and one line as if it
came from the MUD, and writes what happened to the result file. Then it stops the loop, so
the process ends by itself with no sleep and no signal.
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

import bastproxy
from bastproxy.libs.api import API
from bastproxy.libs.asynch import run_asynch
from bastproxy.libs.logger import clear_errors, get_errors
from bastproxy.libs.records import NetworkData, NetworkDataLine, Originated, ProcessDataToClient

COMMAND = "core.pluginm.list"
MUD_LINE = "A line from the mud for the reload test"


def _errors() -> list[str]:
    """The ERROR lines logged since the last call, as text."""
    found = [f"{item['source']}: {item['msg']}" for item in get_errors()]
    clear_errors()
    return found


def _step(api: API, plugin_id: str) -> dict[str, Any]:
    """Reload one plugin, then run a command and a MUD line, returning what happened."""
    clear_errors()
    entry: dict[str, Any] = {"plugin": plugin_id}
    entry["reloaded"] = bool(api("libs.plugins.loader:plugin.reload")(plugin_id))
    entry["loaded_after"] = bool(api("libs.plugins.loader:plugin.is.loaded")(plugin_id))
    entry["reload_errors"] = _errors()

    reply = api("plugins.core.commands:command.run.structured")(COMMAND)
    entry["command_ok"] = bool(reply["ok"])
    entry["command_reason"] = reply["reason"]
    entry["command_errors"] = _errors()

    data = NetworkData([NetworkDataLine(MUD_LINE, originated=Originated.MUD)], owner_id="reload")
    record = ProcessDataToClient(data)
    record()
    # -1 until the record has run its events and its send
    entry["mud_line_ran"] = record.execute_time_taken >= 0
    entry["mud_errors"] = _errors()
    return entry


async def _drive(result_file: Path) -> None:
    """Reload every plugin that allows it, ask the others to refuse, write the result."""
    api = API(owner_id="reload_all_driver")
    result: dict[str, Any] = {"reloadable": [], "refusing": [], "steps": [], "refused": []}
    try:
        not_loaded = list(api("libs.plugins.loader:plugin.list.not.loaded")())
        api("libs.plugins.loader:plugin.load")(not_loaded, exit_on_error=False)
        result["load_errors"] = _errors()

        for plugin_id in sorted(api("libs.plugins.loader:plugin.list.loaded")()):
            info = api("libs.plugins.loader:plugin.info.get")(plugin_id)
            instance = info.runtime_info.plugin_instance
            (result["reloadable"] if instance.can_reload_f else result["refusing"]).append(
                plugin_id
            )

        for plugin_id in result["refusing"]:
            clear_errors()
            refused = not api("libs.plugins.loader:plugin.reload")(plugin_id)
            # the proxy must still work after the refusal
            reply = api("plugins.core.commands:command.run.structured")(COMMAND)
            result["refused"].append(
                {
                    "plugin": plugin_id,
                    "refused": refused,
                    "loaded_after": bool(api("libs.plugins.loader:plugin.is.loaded")(plugin_id)),
                    "command_ok": bool(reply["ok"]),
                }
            )
            _errors()

        for plugin_id in result["reloadable"]:
            result["steps"].append(_step(api, plugin_id))
        result["finished"] = True
    except BaseException as exc:  # report anything, the test decides
        result["crashed"] = f"{type(exc).__name__}: {exc}"
        raise
    finally:
        with result_file.open("w", encoding="utf-8") as handle:
            json.dump(result, handle)
        asyncio.get_running_loop().stop()


def _run_with_driver(result_file: Path) -> None:
    """Queue the driver on the proxy's loop, then run the loop as ``main`` would."""
    API(owner_id="reload_all_driver")("libs.asynch:task.add")(_drive(result_file), "reload all")
    run_asynch()


def main() -> None:
    """Start the proxy with the driver queued. argv[1] is the result file."""
    result_file = Path(sys.argv.pop(1))
    bastproxy.run_asynch = lambda: _run_with_driver(result_file)
    bastproxy.main()


if __name__ == "__main__":
    main()
