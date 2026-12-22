# Project: bastproxy
# Filename: tests/plugins/client/test_names_stay_text.py
#
# File Description: Names of substitutes, aliases and actions are kept as typed (#1130)
#
# By: Bast
"""Names the user picks stay text through the real `PersistentDict` (#1130).

`PersistentDict` used to turn any key `int()` accepts (``"123"``, ``"+5"``, ``"1_0"``)
into an integer. That broke the per-line substitute callback (``sorted`` over mixed
keys) and made an alias such as ``+5`` unmatchable. The plugins below use the real
dict, so the property covers the key handling of the store too.
"""

import tempfile
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from hypothesis import example, given
from hypothesis import strategies as st

from bastproxy.libs.persistentdict import PersistentDict
from bastproxy.plugins.client.actions.plugin import _actions as actions_module
from bastproxy.plugins.client.aliases.plugin import _aliases as aliases_module
from bastproxy.plugins.client.substitutes.plugin import _substitutes as subs_module
from tests.plugins.client.actions.test_actions import _fire
from tests.plugins.client.actions.test_actions import _plugin as actions_plugin
from tests.plugins.client.aliases.test_aliases import _plugin as aliases_plugin
from tests.plugins.client.substitutes.test_substitutes import _line, _run
from tests.plugins.client.substitutes.test_substitutes import _plugin as subs_plugin

# digits, signs, underscores and letters, plus non-ASCII digits that int() accepts
NAMES = st.text(alphabet=list("0123456789+-_.abZ \u0663\u00b2"), min_size=1, max_size=6)


def _stored(path: Path) -> list[Any]:
    """Return the keys of a state file read by a fresh dict."""
    return list(PersistentDict("x", path, "c"))


@pytest.mark.property
@given(name=NAMES)
@example(name="123")
@example(name="+5")
@example(name="1_0")
@example(name="007")
def test_substitute_name_kept_as_typed(name: str) -> None:
    """Invariant: an added name is stored, listed, matched and removed as typed."""
    with tempfile.TemporaryDirectory() as tmp, patch.object(subs_module, "log_to"):
        base = Path(tmp)
        p = subs_plugin(base)
        assert p._api_substitute_add("zz", "aa1", "aa2") is True
        added = p._api_substitute_add(name, "qq1", "qq2")
        if not added:
            assert set(p.substitutes) == {"zz"}
            return
        p.substitutes.sync()
        assert all(isinstance(key, str) for key in p.substitutes)
        assert set(p._api_substitute_list()) == {"zz", name}
        assert p._api_substitute_exists(name) is True
        assert _run(p, _line("qq1 aa1")).line == "qq2 aa2"
        assert set(_stored(base / "substitutes.txt")) == {"zz", name}
        assert p._api_substitute_remove(name) is True
        assert set(p.substitutes) == {"zz"}
        assert _run(p, _line("qq1 aa1")).line == "qq1 aa2"


@pytest.mark.property
@given(name=NAMES)
@example(name="+5")
@example(name="-5")
@example(name="1_0")
@example(name="007")
@example(name="123")
def test_alias_name_kept_as_typed(name: str) -> None:
    """Invariant: an added alias is stored, listed, matched and removed as typed."""
    with tempfile.TemporaryDirectory() as tmp, patch.object(aliases_module, "log_to"):
        base = Path(tmp)
        p = aliases_plugin(base, {"name": name, "match": ""})
        assert p._api_alias_add("zz", "other") is True
        added = p._api_alias_add(name, "go")
        if not added:
            assert set(p.aliases) == {"zz"}
            return
        assert all(isinstance(key, str) for key in p.aliases)
        assert set(p._api_alias_list()) == {"zz", name}
        assert p._api_alias_exists(name) is True
        outcome, text, _depth, matched = p._expand_chain(f"{name} rest", 0, "#bp", count_hits=False)
        assert (outcome, text, matched) == ("inplace", "go rest", name)
        assert set(_stored(base / "aliases.txt")) == {"zz", name}
        assert p._command_remove().success is True
        assert set(p.aliases) == {"zz"}
        assert p._expand_chain(f"{name} rest", 0, "#bp", count_hits=False)[0] == "none"


@pytest.mark.property
@given(name=NAMES)
@example(name="1_0")
@example(name="007")
@example(name="+5")
@example(name="123")
def test_action_name_kept_as_typed(name: str) -> None:
    """Invariant: an added action is stored, listed, fired and removed as typed."""
    with tempfile.TemporaryDirectory() as tmp, patch.object(actions_module, "log_to"):
        base = Path(tmp)
        p = actions_plugin(base, {"name": name, "match": ""})
        assert p._api_action_add("zz", "^a$", "other") is True
        added = p._api_action_add(name, "^x$", "go")
        if not added:
            assert set(p.actions) == {"zz"}
            return
        assert all(isinstance(key, str) for key in p.actions)
        assert set(p._api_action_list()) == {"zz", name}
        assert p._resolve(name) == name
        _fire(p, name, (), {}, "x")
        assert [c.args[0] for c in p.mocks["command.line.run"].call_args_list] == ["go"]
        assert set(_stored(base / "actions.txt")) == {"zz", name}
        assert p._command_remove().success is True
        assert set(p.actions) == {"zz"}


def test_all_digit_substitute_next_to_text_one_runs_on_a_mud_line(tmp_path: Path) -> None:
    """The issue's steps: `123` and `abc` both apply, and the callback does not raise."""
    p = subs_plugin(tmp_path)
    assert p._api_substitute_add("123", "foo", "bar") is True
    assert p._api_substitute_add("abc", "x", "y") is True
    assert list(p.substitutes) == ["123", "abc"]
    assert _run(p, _line("foo x")).line == "bar y"


def test_existing_state_files_load_unchanged(tmp_path: Path) -> None:
    """Files hold string keys; they load as the same names, with nothing rewritten."""
    text = '{"123": {"pattern": "foo", "replacement": "bar", "regex": false}, "abc": {}}'
    path = tmp_path / "substitutes.txt"
    path.write_text(text, encoding="utf-8")
    p = subs_plugin(tmp_path)
    assert list(p.substitutes) == ["123", "abc"]
    p.substitutes.sync()
    assert path.read_text(encoding="utf-8") == text


@pytest.mark.parametrize(
    ("plugin", "accepted", "refused"),
    [
        ("subs", ["123", "007", "1_0"], ["+5", "a b"]),
        ("aliases", ["+5", "-5", "1_0"], ["123", "007"]),
        ("actions", ["1_0", "a1"], ["123", "007", "+5"]),
    ],
)
def test_digit_like_names_are_accepted_or_refused_never_renamed(
    tmp_path: Path, plugin: str, accepted: list[str], refused: list[str]
) -> None:
    """A name is stored as typed or refused with False; it is never changed."""
    with (
        patch.object(actions_module, "log_to"),
        patch.object(aliases_module, "log_to"),
        patch.object(subs_module, "log_to"),
    ):
        if plugin == "subs":
            sp = subs_plugin(tmp_path)
            store, add = sp.substitutes, lambda n: sp._api_substitute_add(n, "a", "b")
        elif plugin == "aliases":
            ap = aliases_plugin(tmp_path)
            store, add = ap.aliases, lambda n: ap._api_alias_add(n, "go")
        else:
            xp = actions_plugin(tmp_path)
            store, add = xp.actions, lambda n: xp._api_action_add(n, "^x$", "go")
        for name in accepted:
            assert add(name) is True
        for name in refused:
            assert add(name) is False
    assert sorted(store) == sorted(accepted)
