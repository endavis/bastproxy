"""Tests for the ntfy publisher and its validators (#591)."""

import base64
import io
import urllib.error
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from bastproxy.libs.net import ntfy
from bastproxy.libs.net.ntfy import (
    NtfyError,
    _header_value,
    publish_ntfy,
    validate_ntfy_server,
    validate_ntfy_topic,
)

TOKEN = "tk_unit_secret_591"


def reply(status: int = 200) -> MagicMock:
    response = MagicMock()
    response.status = status
    response.__enter__.return_value = response
    return response


def publish(result: Any = None, **overrides: Any) -> MagicMock:
    """Run publish_ntfy against a patched urlopen; return the mock."""
    kwargs: dict[str, Any] = {
        "server": "https://ntfy.example.test",
        "topic": "my_topic",
        "title": "Title",
        "message": "Body",
        "priority": 3,
        "tags": ["a", "b"],
        "token": "",
    }
    kwargs.update(overrides)
    with patch.object(ntfy.urllib.request, "urlopen") as urlopen:
        if isinstance(result, BaseException):
            urlopen.side_effect = result
        else:
            urlopen.return_value = result or reply()
        publish_ntfy(**kwargs)
    return urlopen


def http_error(code: int, body: bytes = b"") -> urllib.error.HTTPError:
    return urllib.error.HTTPError(
        "https://ntfy.example.test/my_topic", code, "x", MagicMock(), io.BytesIO(body)
    )


def test_request_shape() -> None:
    urlopen = publish()
    request = urlopen.call_args.args[0]
    assert request.full_url == "https://ntfy.example.test/my_topic"
    assert request.get_method() == "POST"
    assert request.data == b"Body"
    assert request.get_header("Title") == "Title"
    assert request.get_header("Priority") == "3"
    assert request.get_header("Tags") == "a,b"
    assert urlopen.call_args.kwargs["timeout"] == ntfy.SEND_TIMEOUT


def test_trailing_slash_and_utf8_body() -> None:
    urlopen = publish(server="http://h.test:8080/", message="héllo")
    request = urlopen.call_args.args[0]
    assert request.full_url == "http://h.test:8080/my_topic"
    assert request.data == "héllo".encode()


def test_bearer_only_with_token() -> None:
    assert publish().call_args.args[0].get_header("Authorization") is None
    request = publish(token=TOKEN).call_args.args[0]
    assert request.get_header("Authorization") == f"Bearer {TOKEN}"


def test_no_title_or_tags_headers_when_empty() -> None:
    request = publish(title="", tags=[]).call_args.args[0]
    assert request.get_header("Title") is None
    assert request.get_header("Tags") is None


def test_header_value_handling() -> None:
    assert _header_value("a\r\nb") == "a  b"
    encoded = _header_value("héllo\nx")
    assert encoded.startswith("=?UTF-8?B?") and encoded.endswith("?=")
    assert base64.b64decode(encoded[10:-2]).decode() == "héllo x"
    assert encoded.isascii()


def test_non_ascii_title_goes_out_ascii() -> None:
    request = publish(title="café").call_args.args[0]
    assert request.get_header("Title").isascii()


@pytest.mark.parametrize(
    "server",
    ["", "ftp://x.test", "https://", "https://u:p@x.test", "https://u@x.test",
     "https://x.test?a=1", "https://x.test#f", "x.test", "https://x.test:bad"],
)  # fmt: skip
def test_bad_server_raises_before_any_request(server: str) -> None:
    with patch.object(ntfy.urllib.request, "urlopen") as urlopen, pytest.raises(NtfyError):
        publish_ntfy(server, "t", "", "m", 3, [])
    urlopen.assert_not_called()


@pytest.mark.parametrize("topic", ["a/b", "a b", "x" * 65, "t?x", "é"])
def test_bad_topic_raises_before_any_request(topic: str) -> None:
    with patch.object(ntfy.urllib.request, "urlopen") as urlopen, pytest.raises(NtfyError):
        publish_ntfy("https://x.test", topic, "", "m", 3, [])
    urlopen.assert_not_called()


def test_empty_topic_message() -> None:
    with pytest.raises(NtfyError, match="topic setting is not set"):
        publish_ntfy("https://x.test", "", "", "m", 3, [])


@pytest.mark.parametrize("priority", [0, 6, True])
def test_bad_priority(priority: Any) -> None:
    with pytest.raises(NtfyError, match="priority"):
        publish_ntfy("https://x.test", "t", "", "m", priority, [])


def test_validators() -> None:
    assert validate_ntfy_server("https://ntfy.sh") == ""
    assert validate_ntfy_server("http://h.test:8080/base") == ""
    assert validate_ntfy_server(5)
    assert validate_ntfy_topic("") == ""
    assert validate_ntfy_topic("ok-Topic_1") == ""
    assert validate_ntfy_topic("no good")
    assert validate_ntfy_topic(5)


def test_http_error_with_server_text_is_scrubbed_and_cut() -> None:
    body = ('{"error": "bad ' + TOKEN + " " + "x" * 400 + '"}').encode()
    with pytest.raises(NtfyError) as info:
        publish(http_error(401, body), token=TOKEN)
    text = str(info.value)
    assert "ntfy.example.test" in text and "401" in text
    assert TOKEN not in text and "********" in text
    assert len(text) < 400
    assert "my_topic" not in text and "https://" not in text


def test_http_error_unreadable_body() -> None:
    with pytest.raises(NtfyError, match=r"HTTP status 500$"):
        publish(http_error(500, b"<html>"))


def test_non_200_status() -> None:
    with pytest.raises(NtfyError, match="HTTP status 204"):
        publish(reply(204))


@pytest.mark.parametrize("error", [TimeoutError(), urllib.error.URLError(TimeoutError())])
def test_timeout_mapped(error: Exception) -> None:
    with pytest.raises(NtfyError, match="did not answer within 10 seconds"):
        publish(error)


@pytest.mark.parametrize("error", [urllib.error.URLError("refused"), ConnectionResetError("reset")])
def test_unreachable_mapped_without_topic_or_token(error: Exception) -> None:
    with pytest.raises(
        NtfyError, match=r"could not reach the ntfy server ntfy\.example\.test"
    ) as info:
        publish(error, token=TOKEN)
    assert "my_topic" not in str(info.value)


def test_token_in_os_error_is_scrubbed() -> None:
    with pytest.raises(NtfyError) as info:
        publish(OSError(f"boom {TOKEN}"), token=TOKEN)
    assert TOKEN not in str(info.value)
