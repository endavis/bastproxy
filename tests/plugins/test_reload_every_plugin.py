"""Reload every bundled plugin that allows it in a real proxy, and check it still works (#1128).

The proxy runs in a subprocess (``reload_all_driver.py``) with a temporary ``BASTPROXY_HOME``,
a free loopback port and no MUD. Every bundled plugin is loaded. After each reload one command
and one line from the MUD go through the proxy. A plugin that cannot survive a reload must set
``can_reload_f = False``, and the reload is then refused.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

# As the tests/e2e package does: the proxy cannot start on Windows yet (#744).
pytestmark = pytest.mark.skipif(
    sys.platform == "win32",
    reason="the proxy installs SIGHUP/SIGTERM event loop signal handlers, which Windows lacks",
)

DRIVER = Path(__file__).resolve().parent / "reload_all_driver.py"


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port: int = sock.getsockname()[1]
    return port


@pytest.fixture(scope="module")
def report(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    """Boot the proxy once, reload everything, return the driver's report."""
    home = tmp_path_factory.mktemp("bastproxy_home")
    result_file = home / "result.json"
    process = subprocess.run(
        [
            sys.executable,
            str(DRIVER),
            str(result_file),
            "--port",
            str(_free_port()),
            "--IPv4-address",
            "127.0.0.1",
            "--quiet",
        ],
        env={**os.environ, "BASTPROXY_HOME": str(home)},
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert result_file.exists(), f"no report from the proxy: {process.stdout}{process.stderr}"
    data: dict[str, Any] = json.loads(result_file.read_text(encoding="utf-8"))
    assert data.get("finished") is True, data.get("crashed", process.stderr)
    assert process.returncode == 0, process.stderr
    return data


def test_every_bundled_plugin_was_loaded(report: dict[str, Any]) -> None:
    assert report["load_errors"] == []
    assert len(report["reloadable"]) > 20


def test_each_reloadable_plugin_reloads_and_the_proxy_still_works(report: dict[str, Any]) -> None:
    problems = [
        step
        for step in report["steps"]
        if not (
            step["reloaded"]
            and step["loaded_after"]
            and step["command_ok"]
            and step["mud_line_ran"]
            and not step["reload_errors"]
            and not step["command_errors"]
            and not step["mud_errors"]
        )
    ]
    assert problems == []
    assert [step["plugin"] for step in report["steps"]] == report["reloadable"]


def test_plugins_that_cannot_reload_refuse_and_the_proxy_keeps_running(
    report: dict[str, Any],
) -> None:
    assert "plugins.core.settings" in report["refusing"]
    assert all(
        item["refused"] and item["loaded_after"] and item["command_ok"]
        for item in report["refused"]
    )
    assert [item["plugin"] for item in report["refused"]] == report["refusing"]
