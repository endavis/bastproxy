"""Look up the proxy's public IP address through an outside plain-text service (#990)."""

import ipaddress
import urllib.error
import urllib.request
from typing import Any
from urllib.parse import urlsplit

DEFAULT_PUBLIC_IP_URL = "https://api.ipify.org"
LOOKUP_TIMEOUT = 5.0
# an IP address is at most 45 characters; anything much longer is not a plain-text IP reply
MAX_REPLY_BYTES = 256


class PublicIPError(Exception):
    """A public IP lookup failed; the message is meant to be shown to the user."""


def validate_public_ip_url(value: Any) -> str:
    """Validate the lookup URL setting: empty (disabled) or an http or https URL."""
    if not isinstance(value, str):
        return "the public IP URL must be text"
    if value == "":
        return ""
    parts = urlsplit(value)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        return "the public IP URL must be empty (lookups off) or an http or https URL"
    return ""


def fetch_public_ip(url: str, timeout: float = LOOKUP_TIMEOUT) -> str:
    """Ask ``url`` for the public IP address, blocking until it answers or times out.

    Arguments:
        url: an http or https URL of a service that replies with the address as plain text.
        timeout: seconds to wait for the connection and the reply.

    Returns:
        The address in its normal text form.

    Raises:
        PublicIPError: the URL is not http or https, the request failed or timed out,
            the status was not 200, or the reply is not an IP address.
    """
    if validate_public_ip_url(url) or url == "":
        raise PublicIPError("the public IP URL must be an http or https URL")
    try:
        # the scheme is checked above, so urlopen cannot open a file: or custom URL
        with urllib.request.urlopen(url, timeout=timeout) as response:  # nosec B310  # scheme limited to http/https above
            status = response.status
            body = response.read(MAX_REPLY_BYTES)
    except urllib.error.HTTPError as exc:
        raise PublicIPError(f"{url} answered with HTTP status {exc.code}") from exc
    except TimeoutError as exc:
        raise PublicIPError(f"{url} did not answer within {timeout:g} seconds") from exc
    except urllib.error.URLError as exc:
        if isinstance(exc.reason, TimeoutError):
            raise PublicIPError(f"{url} did not answer within {timeout:g} seconds") from exc
        raise PublicIPError(f"could not reach {url}: {exc.reason}") from exc
    except OSError as exc:
        raise PublicIPError(f"could not reach {url}: {exc}") from exc
    if status != 200:
        raise PublicIPError(f"{url} answered with HTTP status {status}")
    try:
        return str(ipaddress.ip_address(body.decode("ascii").strip()))
    except ValueError as exc:
        raise PublicIPError(f"{url} did not reply with an IP address") from exc
