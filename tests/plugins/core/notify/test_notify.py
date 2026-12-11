"""Tests for the notify plugin: routing, sanitising, registry and command (#591)."""

import asyncio
import logging
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from bastproxy.plugins.core.notify.plugin import _notify
from bastproxy.plugins.core.notify.plugin._notify import NotifyPlugin


def make_stub(task_add_error: Exception | None = None) -> MagicMock:
    stub = MagicMock()
    stub.plugin_id = "plugins.core.notify"
    stub.backends = {}
    tasks: list[Any] = []
    stub.tasks = tasks

    def api(name: str) -> Any:
        if name == "libs.asynch:task.add":

            def add(coro: Any, taskname: str) -> None:
                if task_add_error is not None:
                    coro.close()
                    raise task_add_error
                tasks.append(coro)

            return add
        return MagicMock()

    stub.api.side_effect = api
    stub._deliver.side_effect = lambda *a: NotifyPlugin._deliver(stub, *a)
    return stub


def run_tasks(stub: MagicMock) -> None:
    async def runner() -> None:
        for task in stub.tasks:
            await task

    asyncio.run(runner())


def levels(log: MagicMock) -> list[int]:
    return [call.args[1] for call in log.call_args_list]


def send(stub: MagicMock, *args: Any, **kwargs: Any) -> int:
    return NotifyPlugin._api_notify_send(stub, *args, **kwargs)  # type: ignore[no-any-return]


def test_fan_out_to_two_backends() -> None:
    stub = make_stub()
    seen: list[tuple[str, tuple[Any, ...]]] = []
    stub.backends = {
        "a": lambda *args: seen.append(("a", args)),
        "b": lambda *args: seen.append(("b", args)),
    }
    assert send(stub, "T", "M", 4, ["x", " y ", "", 5]) == 2
    run_tasks(stub)
    assert sorted(seen) == [("a", ("T", "M", 4, ["x", "y"])), ("b", ("T", "M", 4, ["x", "y"]))]


def test_failing_backend_logged_without_traceback_others_run() -> None:
    stub = make_stub()
    seen: list[str] = []

    def bad(*args: Any) -> None:
        raise RuntimeError("it broke")

    stub.backends = {"bad": bad, "good": lambda *args: seen.append("ok")}
    with patch.object(_notify, "log_to") as log:
        assert send(stub, "T", "M") == 2
        run_tasks(stub)
    assert seen == ["ok"]
    warnings = [c for c in log.call_args_list if c.args[1] == logging.WARNING]
    assert len(warnings) == 1
    assert "bad" in warnings[0].args
    assert "it broke" in [str(arg) for arg in warnings[0].args]
    assert "exc_info" not in warnings[0].kwargs


def test_no_backends_returns_zero_and_warns() -> None:
    stub = make_stub()
    with patch.object(_notify, "log_to") as log:
        assert send(stub, "T", "M") == 0
    assert levels(log) == [logging.WARNING]


@pytest.mark.parametrize("priority", [0, 6, True, "3", 2.5])
def test_bad_priority_warns_and_becomes_none(priority: Any) -> None:
    stub = make_stub()
    seen: list[Any] = []
    stub.backends = {"a": lambda *args: seen.append(args)}
    with patch.object(_notify, "log_to") as log:
        send(stub, "T", "M", priority)
        run_tasks(stub)
    assert seen[0][2] is None
    assert logging.WARNING in levels(log)


def test_bad_tags_warn_and_become_empty() -> None:
    stub = make_stub()
    seen: list[Any] = []
    stub.backends = {"a": lambda *args: seen.append(args)}
    with patch.object(_notify, "log_to") as log:
        send(stub, 1, 2, None, "notalist")
        run_tasks(stub)
    assert seen == [("1", "2", None, [])]
    assert logging.WARNING in levels(log)


def test_task_add_failure_never_raises() -> None:
    stub = make_stub(task_add_error=RuntimeError("no loop"))
    stub.backends = {"a": lambda *args: None}
    with patch.object(_notify, "log_to") as log:
        assert send(stub, "T", "M") == 0
    assert logging.WARNING in levels(log)


def test_message_text_not_logged_above_debug() -> None:
    stub = make_stub()
    stub.backends = {"a": lambda *args: None}
    with patch.object(_notify, "log_to") as log:
        send(stub, "TITLE-SECRET", "MESSAGE-SECRET")
    for task in stub.tasks:
        task.close()
    for call in log.call_args_list:
        if call.args[1] > logging.DEBUG:
            assert "MESSAGE-SECRET" not in str(call)


def test_register_replace_unregister_list() -> None:
    stub = make_stub()
    first, second = (lambda *a: None), (lambda *a: None)
    NotifyPlugin._api_backend_register(stub, "o", first)
    NotifyPlugin._api_backend_register(stub, "o", second)
    assert stub.backends == {"o": second}
    assert NotifyPlugin._api_backend_list(stub) == ["o"]
    NotifyPlugin._api_backend_unregister(stub, "o")
    NotifyPlugin._api_backend_unregister(stub, "o")
    assert NotifyPlugin._api_backend_list(stub) == []


def test_register_non_callable_logs_error() -> None:
    stub = make_stub()
    with patch.object(_notify, "log_to") as log:
        NotifyPlugin._api_backend_register(stub, "o", "nope")
    assert stub.backends == {}
    assert levels(log) == [logging.ERROR]


def test_unload_drops_backend() -> None:
    stub = make_stub()
    stub.backends = {"o": lambda *a: None, "keep": lambda *a: None}
    stub.api.side_effect = lambda name: lambda: {"plugin_id": "o"}
    NotifyPlugin._eventcb_plugin_unloaded(stub)
    assert list(stub.backends) == ["keep"]


def test_backends_command() -> None:
    stub = make_stub()
    assert "No notification backend" in NotifyPlugin._command_backends(stub).message[0]
    stub.backends = {"plugins.client.ntfy": lambda *a: None}
    result = NotifyPlugin._command_backends(stub)
    assert result.success and any("plugins.client.ntfy" in line for line in result.message)


def test_reload_dependents_set() -> None:
    stub = make_stub()
    NotifyPlugin._phook_init_plugin(stub)
    assert stub.reload_dependents_f is True
    assert stub.backends == {}
