"""Tests for the log placeholder builder."""

from bastproxy.libs.logger import input_placeholder


def test_default_context() -> None:
    assert input_placeholder("abcd\r\n") == "<input before login, 6 chars>"


def test_empty_line() -> None:
    assert input_placeholder("") == "<input before login, 0 chars>"


def test_custom_context_hides_line() -> None:
    result = input_placeholder("hello", "input while echo is off")
    assert result == "<input while echo is off, 5 chars>"
    assert "hello" not in result


def test_echo_off_placeholder_strips_the_line_ending() -> None:
    from bastproxy.libs.logger import echo_off_placeholder

    assert echo_off_placeholder("abcd\r\n") == "<input while echo is off, 4 chars>"
    assert echo_off_placeholder(b"abcd") == "<input while echo is off, 4 chars>"


def test_redact_typed_setting_hides_the_value_of_a_secret_setting() -> None:
    from bastproxy.libs.logger import redact_typed_setting, register_secret_setting

    register_secret_setting("tk_masktest")
    secret = "tk_VALUE_do_not_log"
    assert (
        redact_typed_setting(f"#bp.client.x.set tk_masktest {secret}\r\n")
        == "#bp.client.x.set tk_masktest ********"
    )
    assert (
        redact_typed_setting(f"#bp.core.settings.pset tk_masktest {secret} -p plugins.client.x")
        == "#bp.core.settings.pset tk_masktest ********"
    )
    assert (
        redact_typed_setting(f"#bp.client.x.set -p plugins.client.x tk_masktest {secret}")
        == "#bp.client.x.set -p plugins.client.x tk_masktest ********"
    )


def test_redact_typed_setting_leaves_other_lines_alone() -> None:
    from bastproxy.libs.logger import redact_typed_setting, register_secret_setting

    register_secret_setting("tk_masktest")
    for line in (
        "#bp.client.x.set other value",
        "#bp.client.x.set tk_masktest",
        "say tk_masktest value",
        "#bp.client.x.list tk_masktest value",
    ):
        assert redact_typed_setting(line) == line
