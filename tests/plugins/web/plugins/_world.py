"""A stand-in for the plugin, settings and commands APIs, with made-up plugins (#919).

This docstring is the help text of the demo alpha plugin."""

import argparse
import enum
import functools
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

from bastproxy.plugins.core.colors.libs._tokenizer import escape_at
from bastproxy.plugins.core.colors.plugin._colors import _text_spans
from bastproxy.plugins.core.settings.libs._settinginfo import (
    SettingInfo,
    SettingValidationError,
    choices_error,
)
from bastproxy.plugins.core.settings.plugin._settings import SettingsPlugin

ALPHA = "plugins.demo.alpha"
BETA = "plugins.demo.beta"
CORE = "plugins.demo.core"
LOOKALIKE = "plugins.demo.alphabet"
DEMO_PATH = Path("some") / "demo" / "dir"


class Mode(enum.Enum):
    FAST = 1


def _logged(func: Callable[..., Any]) -> Callable[..., Any]:
    @functools.wraps(func)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        return func(*args, **kwargs)

    return wrapper


class DemoPlugin:
    """Holds a decorated method, as a plugin's API methods are."""

    @_logged
    def go(self, a: int | None = None, *, fast: bool = False, path: Path = DEMO_PATH) -> str:
        return "x"


def _plain(name: str, count: int = 0) -> Callable[..., Any]:
    return lambda: None


def _with_defaults(
    owner: str, mode: Mode = Mode.FAST, tags: list[str] | None = None, label: str = "x" * 60
) -> list[str]:
    return []


def _api_item(func: Callable[..., Any], description: list[str], count: int = 0) -> SimpleNamespace:
    return SimpleNamespace(tfunction=func, description=description, count=count)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="alpha.go", description="\nmove somewhere\nmore text")
    parser.add_argument("target", help="where to go", nargs="?", default="home")
    parser.add_argument("-s", "--speed", help="how fast, default %(default)s", default=3, type=int)
    parser.add_argument("--mode", help="the mode", choices=["a", "b"], required=True)
    parser.add_argument("--hidden", help=argparse.SUPPRESS, action="store_true")
    parser.add_argument("--verbose", help="be loud", action="store_true")
    return parser


def _command(plugin_id: str, name: str, parser: argparse.ArgumentParser) -> SimpleNamespace:
    return SimpleNamespace(
        name=name,
        full_cmd=f"#bp.{plugin_id.removeprefix('plugins.')}.{name}",
        group="Demo",
        short_help="short",
        arg_parser=parser,
    )


def _positive(value: int) -> str:
    return "must be positive" if value < 1 else ""


class World:
    """Plugins, settings and commands, and the API lookup over them."""

    def __init__(self) -> None:
        self.loaded = [BETA, ALPHA, CORE]
        self.infos = {
            ALPHA: SimpleNamespace(
                name="Alpha",
                short_name="alpha",
                package="demo",
                version=2,
                purpose="does alpha",
                is_required=False,
                package_import_location="tests.plugins.web.plugins._world",
            ),
            BETA: SimpleNamespace(
                name="Beta",
                short_name="beta",
                package="demo",
                version=1,
                purpose="does beta",
                is_required=False,
                package_import_location="none.such",
            ),
            CORE: SimpleNamespace(
                name="Core",
                short_name="core",
                package="demo",
                version=1,
                purpose="required",
                is_required=True,
                package_import_location="none.such",
            ),
        }
        self.reloadable = {ALPHA: True, BETA: False, CORE: True}
        self.settings: dict[str, dict[str, SettingInfo]] = {
            ALPHA: {
                "count": SettingInfo("count", 5, "a count", int, validator=_positive),
                "label": SettingInfo("label", "x", "a label", str),
                "fixed": SettingInfo("fixed", "f", "cannot change", str, readonly=True),
                "inner": SettingInfo("inner", "i", "hidden one", str, hidden=True),
                "token": SettingInfo("token", "sekrit-default", "a token", str, secret=True),
            },
            BETA: {},
            CORE: {},
        }
        self.values: dict[str, dict[str, Any]] = {
            pid: {n: i.default for n, i in infos.items()} for pid, infos in self.settings.items()
        }
        self.values[ALPHA]["token"] = "sekrit-value"
        self.commands: dict[str, dict[str, Any]] = {
            ALPHA: {
                "go": _command(ALPHA, "go", _parser()),
                "default": _command(ALPHA, "default", argparse.ArgumentParser()),
            }
        }
        self.set_calls: list[tuple[Any, ...]] = []
        self.caller = ALPHA
        self.apis: dict[str, SimpleNamespace] = {
            f"{ALPHA}:zeta": _api_item(
                _with_defaults,
                ["Zeta does @Y things", "Returns: a list", "Args are @@ literal"],
                4,
            ),
            f"{ALPHA}:alpha.go": _api_item(DemoPlugin().go, ["go somewhere"], 2),
            f"{LOOKALIKE}:other": _api_item(_plain("other"), ["not alpha's"]),
        }
        stub = MagicMock()
        stub.plugin_id = "plugins.core.settings"
        stub.settings_map = {
            n: [
                p for p in self.settings if n in self.settings[p] and not self.settings[p][n].hidden
            ]
            for p in self.settings
            for n in self.settings[p]
        }
        stub.format_setting_for_print = lambda p, n: str(self.values[p][n])
        stub.api = self.api
        self._stub = stub

    # the APIs
    def _set(self, plugin_id: str, setting: str, value: Any) -> bool:
        info = self.settings[plugin_id][setting]
        converted = info.stype(value)
        if error := choices_error(info, converted):
            raise SettingValidationError(error)
        if info.validator and (error := info.validator(converted)):
            raise SettingValidationError(error)
        self.set_calls.append((plugin_id, setting, converted))
        self.values[plugin_id][setting] = converted
        return True

    def _reset(self, plugin_id: str, setting: str) -> None:
        self.values[plugin_id][setting] = self.settings[plugin_id][setting].default

    def from_user(
        self, setting: str, value: str | None, plugin_id: str = "", reset: bool = False
    ) -> tuple[bool, list[str]]:
        return SettingsPlugin._api_setting_set_from_user(  # type: ignore[no-any-return]
            self._stub, setting, value, plugin_id, reset
        )

    def _data_list(self, top_level: str = "") -> list[dict[str, Any]]:
        return [
            {"toplevel": name.split(":")[0], "full_api_name": name}
            for name in sorted(self.apis)
            if name.startswith(top_level)
        ]

    def api(self, name: str) -> Callable[..., Any]:
        table: dict[str, Callable[..., Any]] = {
            "libs.plugins.loader:plugin.list.loaded": lambda: list(self.loaded),
            "libs.plugins.loader:plugin.info.get": lambda p: self.infos[p],
            "libs.plugins.loader:plugin.instance.get": lambda p: SimpleNamespace(
                can_reload_f=self.reloadable[p]
            ),
            "libs.plugins.loader:plugin.is.loaded": lambda p: p in self.loaded,
            "plugins.core.settings:setting.list": lambda p: self.settings.get(p, {}),
            "plugins.core.settings:setting.get": lambda p, n: self.values[p][n],
            "plugins.core.settings:setting.info.get": lambda p, n: self.settings.get(p, {}).get(n),
            "plugins.core.settings:setting.set": self._set,
            "plugins.core.settings:setting.reset": self._reset,
            "plugins.core.settings:setting.set.from.user": self.from_user,
            "plugins.core.settings:setting.is.hidden": lambda p, n: self.settings[p][n].hidden,
            "plugins.core.commands:command.data.get": lambda p: self.commands.get(p, {}),
            "libs.api:data.list": self._data_list,
            "libs.api:data.get": lambda name: self.apis.get(name),
            "libs.api:caller.owner.get": lambda ignore_owner_list=None: self.caller,
            "libs.plugins.loader:plugin.id.is.valid": lambda p: p.startswith("plugins."),
            "plugins.core.colors:colorcode.escape": escape_at,
            "plugins.core.colors:colorcode.to.spans": _text_spans,
        }
        return table[name]
