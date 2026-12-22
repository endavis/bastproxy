"""The text of a typed line written to the network data log (#1115)."""

from collections.abc import Callable
from typing import Any

import pytest

from bastproxy.libs.typedline import OFFSET_API, PREFIX_API, typed_line_for_log

SECRET = "tk_SECRET_do_not_log"


class _Api:
    def __init__(self, offset: Any = None, prefix: Any = "#bp") -> None:
        self.offset = offset
        self.prefix = prefix
        self.calls: list[str] = []

    def __call__(self, name: str) -> Callable[..., Any]:
        def call(*args: Any, **_kwargs: Any) -> Any:
            self.calls.append(name)
            value = self.prefix if name == PREFIX_API else self.offset
            if isinstance(value, Exception):
                raise value
            return value(*args) if callable(value) else value

        return call


def test_a_line_with_no_secret_is_returned_byte_for_byte() -> None:
    for line in ("say hello\r\n", "#bp.core.proxy.info -h\r\n", "", "  #bp x\n"):
        assert typed_line_for_log(_Api(None), line) == line


def test_the_secret_text_is_replaced_by_the_mask() -> None:
    line = f"#bp.core.ssc.proxypw {SECRET}\r\n"
    logged = typed_line_for_log(_Api(len("#bp.core.ssc.proxypw ")), line)
    assert logged == "#bp.core.ssc.proxypw ********"


def test_a_line_without_the_prefix_is_not_checked() -> None:
    api = _Api(0)
    assert typed_line_for_log(api, f"say {SECRET}") == f"say {SECRET}"
    assert OFFSET_API not in api.calls


def test_a_line_that_holds_the_prefix_in_a_later_segment_is_checked() -> None:
    api = _Api(lambda text: text.index("#bp") + 6)
    assert typed_line_for_log(api, f"say hi | #bp.x {SECRET}") == "say hi | #bp.x ********"


@pytest.mark.parametrize("answer", [RuntimeError(SECRET), -1, 9999, "3", True])
def test_a_failing_or_invalid_answer_logs_only_the_length(
    answer: Any, caplog: pytest.LogCaptureFixture
) -> None:
    line = f"#bp.core.ssc.proxypw {SECRET}\r\n"
    logged = typed_line_for_log(_Api(answer), line)
    assert logged == f"<input not checked, {len(line) - 2} chars>"
    assert SECRET not in caplog.text


def test_a_failing_prefix_lookup_logs_only_the_length() -> None:
    logged = typed_line_for_log(_Api(None, prefix=RuntimeError("x")), f"say {SECRET}")
    assert SECRET not in logged
    assert logged.startswith("<input not checked")


def test_the_same_line_gives_the_same_text_for_telnet_and_web_input() -> None:
    api = _Api(lambda text: text.index("tk_"))
    telnet_line = f"#bp.core.ssc.mudpw {SECRET}\r\n"
    web_line = telnet_line.rstrip("\r\n")
    assert typed_line_for_log(api, telnet_line) == typed_line_for_log(api, web_line)
