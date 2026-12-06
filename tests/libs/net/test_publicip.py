"""Tests for the public IP lookup and its URL validator (#990)."""

import urllib.error
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from bastproxy.libs.net import publicip
from bastproxy.libs.net.publicip import PublicIPError, fetch_public_ip, validate_public_ip_url


def reply(body: bytes, status: int = 200) -> MagicMock:
    response = MagicMock()
    response.status = status
    response.read.return_value = body
    response.__enter__.return_value = response
    return response


def fetch_with(result: Any) -> str:
    with patch.object(publicip.urllib.request, "urlopen") as urlopen:
        if isinstance(result, Exception):
            urlopen.side_effect = result
        else:
            urlopen.return_value = result
        return fetch_public_ip("https://example.test/ip", timeout=2)


@pytest.mark.parametrize(
    ("body", "expected"),
    [(b"203.0.113.7\n", "203.0.113.7"), (b" 2001:db8::1 ", "2001:db8::1")],
)
def test_fetch_returns_validated_address(body: bytes, expected: str) -> None:
    assert fetch_with(reply(body)) == expected


def test_fetch_passes_url_and_timeout() -> None:
    with patch.object(publicip.urllib.request, "urlopen", return_value=reply(b"1.2.3.4")) as u:
        fetch_public_ip("http://example.test/x", timeout=3)
    u.assert_called_once_with("http://example.test/x", timeout=3)


@pytest.mark.parametrize("body", [b"<html>nope</html>", b"", b"999.1.1.1", b"\xff\xfe"])
def test_fetch_rejects_a_reply_that_is_not_an_ip(body: bytes) -> None:
    with pytest.raises(PublicIPError, match="IP address"):
        fetch_with(reply(body))


def test_fetch_rejects_non_200_status() -> None:
    with pytest.raises(PublicIPError, match="204"):
        fetch_with(reply(b"1.2.3.4", status=204))


def test_fetch_reports_http_error() -> None:
    error = urllib.error.HTTPError("https://example.test/ip", 503, "busy", MagicMock(), None)
    with pytest.raises(PublicIPError, match="503"):
        fetch_with(error)


def test_fetch_reports_timeout() -> None:
    with pytest.raises(PublicIPError, match="within 2 seconds"):
        fetch_with(TimeoutError())
    with pytest.raises(PublicIPError, match="within 2 seconds"):
        fetch_with(urllib.error.URLError(TimeoutError()))


def test_fetch_reports_unreachable() -> None:
    with pytest.raises(PublicIPError, match="could not reach"):
        fetch_with(urllib.error.URLError("no route"))
    with pytest.raises(PublicIPError, match="could not reach"):
        fetch_with(ConnectionResetError("reset"))


@pytest.mark.parametrize("url", ["file:///etc/passwd", "ftp://example.test/ip", "", "example.test"])
def test_fetch_refuses_other_schemes_without_a_request(url: str) -> None:
    with (
        patch.object(publicip.urllib.request, "urlopen") as urlopen,
        pytest.raises(PublicIPError, match="http or https"),
    ):
        fetch_public_ip(url)
    urlopen.assert_not_called()


@pytest.mark.parametrize("value", ["", "http://a.test/ip", "https://api.ipify.org"])
def test_validator_accepts(value: str) -> None:
    assert validate_public_ip_url(value) == ""


@pytest.mark.parametrize("value", ["ftp://a.test", "file:///x", "a.test", "https://", 5, None])
def test_validator_rejects(value: Any) -> None:
    assert validate_public_ip_url(value) != ""
