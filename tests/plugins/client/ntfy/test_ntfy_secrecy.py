"""The ntfy access token never reaches logs, command output, client text or exceptions (#591)."""

import asyncio
import io
import logging
import urllib.error
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from bastproxy.libs.net import ntfy as ntfy_lib
from bastproxy.libs.net.ntfy import NtfyError, publish_ntfy
from bastproxy.plugins.client.ntfy.plugin import _ntfy
from bastproxy.plugins.core.notify.plugin import _notify
from bastproxy.plugins.core.notify.plugin._notify import NotifyPlugin

from .conftest import TOKEN, make_stub, run_test_command

SPY = logging.getLogger("secrecy_spy")


def spy_log(sources: Any, level: int, msg: object, *args: object, **kwargs: Any) -> None:
    """Stand-in for log_to that logs every level, formatted, to a logger caplog captures."""
    SPY.log(level, msg, *args, exc_info=kwargs.get("exc_info"))


def ok_response() -> MagicMock:
    response = MagicMock()
    response.status = 200
    response.__enter__.return_value = response
    return response


def leaking_http_error() -> urllib.error.HTTPError:
    body = f'{{"error": "invalid token {TOKEN}"}}'.encode()
    return urllib.error.HTTPError(
        "https://ntfy.example.test/my_topic", 401, "x", MagicMock(), io.BytesIO(body)
    )


@pytest.fixture
def wired(caplog: pytest.LogCaptureFixture) -> Any:
    """notify and ntfy stand-ins joined together, the real publish_ntfy, logging at DEBUG."""
    caplog.set_level(logging.DEBUG)
    notify = MagicMock()
    notify.plugin_id = "plugins.core.notify"
    tasks: list[Any] = []
    notify.api.side_effect = lambda name: lambda coro, taskname: tasks.append(coro)
    notify._deliver.side_effect = lambda *a: NotifyPlugin._deliver(notify, *a)
    stub = make_stub(token=TOKEN)
    stub.publish = publish_ntfy
    notify.backends = {"plugins.client.ntfy": stub._send}
    notify.tasks = tasks
    notify.ntfy = stub
    with (
        patch.object(_notify, "log_to", spy_log),
        patch.object(_ntfy, "log_to", spy_log),
    ):
        yield notify


def deliver(notify: Any) -> int:
    handed = NotifyPlugin._api_notify_send(notify, "Title", "Body", 3, ["tag"])

    async def runner() -> None:
        for task in notify.tasks:
            await task

    asyncio.run(runner())
    return int(handed)


def test_successful_send_hides_token_but_sends_it(
    wired: Any, caplog: pytest.LogCaptureFixture
) -> None:
    with patch.object(ntfy_lib.urllib.request, "urlopen", return_value=ok_response()) as urlopen:
        assert deliver(wired) == 1
    assert urlopen.call_args.args[0].get_header("Authorization") == f"Bearer {TOKEN}"
    assert TOKEN not in caplog.text


def test_failing_send_hides_token(wired: Any, caplog: pytest.LogCaptureFixture) -> None:
    with patch.object(ntfy_lib.urllib.request, "urlopen", side_effect=leaking_http_error()):
        assert deliver(wired) == 1
    assert "401" in caplog.text
    assert TOKEN not in caplog.text


def test_publish_exception_text_hides_token() -> None:
    with (
        patch.object(ntfy_lib.urllib.request, "urlopen", side_effect=leaking_http_error()),
        pytest.raises(NtfyError) as info,
    ):
        publish_ntfy("https://ntfy.example.test", "my_topic", "T", "M", 3, [], TOKEN)
    assert TOKEN not in str(info.value)
    assert TOKEN not in repr(info.value)
    assert info.value.__cause__ is None


def test_test_command_success_hides_token(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    stub = make_stub(token=TOKEN)
    stub.publish = publish_ntfy
    with (
        patch.object(_ntfy, "log_to", spy_log),
        patch.object(ntfy_lib.urllib.request, "urlopen", return_value=ok_response()) as urlopen,
    ):
        result, sent = run_test_command(stub)
    assert urlopen.call_args.args[0].get_header("Authorization") == f"Bearer {TOKEN}"
    assert sent == ["ntfy test notification sent"]
    assert TOKEN not in " ".join(result.message) + " ".join(sent) + caplog.text


def test_test_command_failure_hides_token(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    stub = make_stub(token=TOKEN)
    stub.publish = publish_ntfy
    with (
        patch.object(_ntfy, "log_to", spy_log),
        patch.object(ntfy_lib.urllib.request, "urlopen", side_effect=leaking_http_error()),
    ):
        result, sent = run_test_command(stub)
    assert sent and sent[0].startswith("ntfy test failed:")
    assert TOKEN not in " ".join(result.message) + " ".join(sent) + caplog.text
