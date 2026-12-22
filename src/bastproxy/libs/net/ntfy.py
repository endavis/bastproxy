"""Publish a message to an ntfy server over HTTP (#591).

The topic is the only protection on a public server such as ntfy.sh, and the access token is a
credential, so no error text here names the topic or the URL path or carries the token: errors
name the server host only, and any text a server sends back is scrubbed of the token.
"""

import base64
import json
import re
import urllib.error
import urllib.request
from typing import Any
from urllib.parse import quote, urlsplit

DEFAULT_NTFY_SERVER = "https://ntfy.sh"
SEND_TIMEOUT = 10.0
# an ntfy error reply is a short JSON object; anything past this is not read
MAX_REPLY_BYTES = 1024
# the most characters of a server's own error text that go into a message
MAX_SERVER_TEXT = 200
TOPIC_RE = re.compile(r"^[-_A-Za-z0-9]{1,64}$")
MIN_PRIORITY = 1
MAX_PRIORITY = 5
MASK = "********"


class NtfyError(Exception):
    """A publish failed; the message is meant to be shown to the user and holds no secrets."""


class _RedirectRefused(Exception):  # noqa: N818  # internal signal, turned into NtfyError
    """The server answered with a redirect; ``location_host`` is the host it named, or ""."""

    def __init__(self, status: int, location_host: str) -> None:
        super().__init__(status, location_host)
        self.status = status
        self.location_host = location_host


class _RefuseRedirect(urllib.request.HTTPRedirectHandler):
    """Refuse every redirect (301, 302, 303, 307, 308) so the message goes to one server only."""

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> None:
        try:
            location_host = urlsplit(newurl).hostname or ""
        except ValueError:
            location_host = ""
        fp.close()  # nothing else will read the refused answer
        raise _RedirectRefused(code, location_host)


_OPENER = urllib.request.build_opener(_RefuseRedirect)


def validate_ntfy_server(value: Any) -> str:
    """Validate the server setting: an http or https URL without credentials, query or fragment."""
    if not isinstance(value, str):
        return "the ntfy server must be text"
    message = "the ntfy server must be an http or https URL such as https://ntfy.sh"
    try:
        parts = urlsplit(value)
        has_credentials = parts.username is not None or parts.password is not None
        _ = parts.port
    except ValueError:
        return message
    if parts.scheme not in ("http", "https") or not parts.netloc or not parts.hostname:
        return message
    if has_credentials:
        return "the ntfy server must not hold a user name or password: use the token setting"
    if parts.query or parts.fragment:
        return "the ntfy server must not have a query or a fragment"
    return ""


def validate_ntfy_topic(value: Any) -> str:
    """Validate the topic setting: empty (not set yet) or 1 to 64 letters, digits, - and _."""
    if not isinstance(value, str):
        return "the ntfy topic must be text"
    if value == "":
        return ""
    if not TOPIC_RE.match(value):
        return "the ntfy topic must be 1 to 64 letters, digits, - or _"
    return ""


def _header_value(text: str) -> str:
    """Make ``text`` safe as an HTTP header value.

    CR and LF become spaces; text that is not ASCII is encoded as an RFC 2047 UTF-8 word,
    which ntfy decodes, because ``http.client`` refuses non-latin-1 header values.
    """
    cleaned = text.replace("\r", " ").replace("\n", " ")
    if cleaned.isascii():
        return cleaned
    return "=?UTF-8?B?" + base64.b64encode(cleaned.encode("utf-8")).decode("ascii") + "?="


def _scrub(text: str, token: str) -> str:
    """Replace the token in ``text`` with a mask."""
    return text.replace(token, MASK) if token else text


def _server_error_text(exc: urllib.error.HTTPError, token: str) -> str:
    """Return the ``error`` text of an ntfy JSON error reply, scrubbed and cut short, or ""."""
    try:
        data = json.loads(exc.read(MAX_REPLY_BYTES).decode("utf-8", "replace"))
    except (OSError, ValueError, AttributeError):
        return ""
    text = data.get("error") if isinstance(data, dict) else None
    if not isinstance(text, str) or not text.strip():
        return ""
    return _scrub(" ".join(text.split()), token)[:MAX_SERVER_TEXT]


def publish_ntfy(  # nosec B107  # the empty token default means "no token", not a password
    server: str,
    topic: str,
    title: str,
    message: str,
    priority: int,
    tags: list[str],
    token: str = "",
    timeout: float = SEND_TIMEOUT,
) -> None:
    """Publish a message to ``topic`` on ``server``, blocking until it answers or times out.

    Arguments:
        server: an http or https URL of an ntfy server.
        topic: the topic to publish to.
        title: the message title; empty sends none.
        message: the message text.
        priority: 1 (min) to 5 (max).
        tags: ntfy tags, which ntfy shows as emoji or text.
        token: an access token sent as a Bearer header; empty sends none.
        timeout: seconds to wait for the connection and the reply.

    Raises:
        NtfyError: the server or topic is invalid, the request failed or timed out, or the
            status was not 200. The message holds neither the token nor the topic.
    """
    problem = validate_ntfy_server(server)
    if problem:
        raise NtfyError(problem)
    if topic == "":
        raise NtfyError("the topic setting is not set")
    problem = validate_ntfy_topic(topic)
    if problem:
        raise NtfyError(problem)
    if isinstance(priority, bool) or not MIN_PRIORITY <= priority <= MAX_PRIORITY:
        raise NtfyError(f"the priority must be from {MIN_PRIORITY} to {MAX_PRIORITY}")
    host = urlsplit(server).netloc
    headers = {"Priority": str(int(priority))}
    if title:
        headers["Title"] = _header_value(title)
    if tags:
        headers["Tags"] = _header_value(",".join(tags))
    if token:
        headers["Authorization"] = f"Bearer {token}"
    url = server.rstrip("/") + "/" + quote(topic, safe="")
    request = urllib.request.Request(  # scheme limited to http/https above
        url, data=message.encode("utf-8"), headers=headers, method="POST"
    )
    try:
        with _OPENER.open(request, timeout=timeout) as response:  # nosec B310  # scheme limited to http/https above
            status = response.status
    except _RedirectRefused as exc:
        # only the status and the host of the Location header: its path or query could hold a topic
        target = f" to {exc.location_host}" if exc.location_host else ""
        raise NtfyError(
            f"the ntfy server {host} answered with HTTP status {exc.status}, a redirect{target}; "
            "redirects are not followed, so set the server setting to the final address"
        ) from None
    except urllib.error.HTTPError as exc:
        text = f"the ntfy server {host} answered with HTTP status {exc.code}"
        detail = _server_error_text(exc, token)
        raise NtfyError(_scrub(f"{text}: {detail}" if detail else text, token)) from None
    except TimeoutError:
        raise NtfyError(
            f"the ntfy server {host} did not answer within {timeout:g} seconds"
        ) from None
    except urllib.error.URLError as exc:
        if isinstance(exc.reason, TimeoutError):
            raise NtfyError(
                f"the ntfy server {host} did not answer within {timeout:g} seconds"
            ) from None
        raise NtfyError(
            _scrub(f"could not reach the ntfy server {host}: {exc.reason}", token)
        ) from None
    except OSError as exc:
        raise NtfyError(_scrub(f"could not reach the ntfy server {host}: {exc}", token)) from None
    if status != 200:
        raise NtfyError(f"the ntfy server {host} answered with HTTP status {status}")
