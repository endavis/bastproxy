"""``main()`` hands ``bastproxy plugin ...`` to the install command (#972)."""

import sys

import pytest

import bastproxy
from bastproxy.libs import plugininstall


def test_plugin_argument_dispatches(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[tuple[list[str], object]] = []

    def fake(argv: list[str], home: object) -> int:
        seen.append((argv, home))
        return 3

    monkeypatch.setattr(plugininstall, "run_cli", fake)
    monkeypatch.setattr(sys, "argv", ["bastproxy", "plugin", "list", "x"])
    with pytest.raises(SystemExit) as exc:
        bastproxy.main()
    assert exc.value.code == 3
    assert seen == [(["list", "x"], bastproxy.BASTPROXY_HOME)]


def test_other_arguments_do_not_dispatch(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(*_a: object, **_k: object) -> int:
        raise AssertionError("must not dispatch")

    monkeypatch.setattr(plugininstall, "run_cli", fail)
    monkeypatch.setattr(sys, "argv", ["bastproxy", "--help"])
    with pytest.raises(SystemExit) as exc:
        bastproxy.main()
    assert exc.value.code == 0
