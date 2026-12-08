# Project: bastproxy
# Filename: tests/libs/test_conditions.py
#
# File Description: Tests for the shared GMCP condition module
#
# By: Bast
"""Unit tests for `bastproxy.libs.conditions` (issue #1007)."""

from collections.abc import Callable
from typing import Any

import pytest

from bastproxy.libs.conditions import (
    Condition,
    check,
    evaluate,
    parse_condition_text,
    parse_conditions,
    paths,
    source_lookup,
)
from bastproxy.plugins.core.triggers.plugin import _conditions as shim


def _holds(text: str, cache: dict[str, Any]) -> bool:
    return check((parse_condition_text(text),), cache.get)


VITALS = {"char.vitals": {"hp": 50, "text": "abc", "flag": True, "num": "7"}}


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("char.vitals.hp=50", True),
        ("char.vitals.hp=51", False),
        ("char.vitals.hp!=51", True),
        ("char.vitals.hp!=50", False),
        ("char.vitals.hp>49", True),
        ("char.vitals.hp>50", False),
        ("char.vitals.hp>=50", True),
        ("char.vitals.hp<51", True),
        ("char.vitals.hp<50", False),
        ("char.vitals.hp<=50", True),
        ("char.vitals.hp<=49", False),
        ("char.vitals.num=7.0", True),
        ("char.vitals.num>6", True),
        ("char.vitals.text=abc", True),
        ("char.vitals.text!=abc", False),
        ("char.vitals.flag=true", True),
        ("char.vitals.flag=false", False),
        ("char.vitals.flag>0", False),
        ("char.vitals.text>1", False),
    ],
)
def test_operators(text: str, expected: bool) -> None:
    """Every operator compares numbers, numeric strings, text and bools."""
    assert _holds(text, VITALS) is expected


@pytest.mark.parametrize(
    "text",
    ["char.vitals.hp >= 50", "char.vitals.hp>=50", " char.vitals.hp  >=  50 "],
)
def test_spacing(text: str) -> None:
    """Spaces around the operator and operand do not matter."""
    assert parse_condition_text(text) == Condition("char.vitals.hp", ">=", "50", 50.0)


@pytest.mark.parametrize(
    "text",
    [
        "char.vitals.hp",
        "=5",
        "char.vitals.hp=",
        "a..b=1",
        ".a=1",
        "a.=1",
        "a:b=1",
        "a.b>x",
        "a.b>nan",
        "a.b>inf",
        "a.b=5% of c",
        "a.b!=5% of c",
        "a.b<5%",
        "a.b<x% of c",
        "a.b<5% of c..d",
        "a.b<5% of c:d",
        "a.b<5% of",
        5,
    ],
)
def test_rejections(text: Any) -> None:
    """Bad texts raise a ValueError that mentions when."""
    with pytest.raises(ValueError, match="when"):
        parse_condition_text(text)


def test_colon_is_reserved() -> None:
    """A colon in a path is refused so it can become a source prefix later."""
    with pytest.raises(ValueError, match="reserved"):
        parse_condition_text("other:x.y=1")


def test_percentage_form() -> None:
    """hp<25% of maxhp holds below 25 percent only."""
    condition = parse_condition_text("hp<25% of maxhp")
    assert condition == Condition("hp", "<", "25", 25.0, "maxhp")
    assert check((condition,), {"hp": 24, "maxhp": 100}.get) is True
    assert check((condition,), {"hp": 25, "maxhp": 100}.get) is False
    assert parse_condition_text("hp<25% OF maxhp") == condition


def test_percentage_boundary_and_large() -> None:
    """>= holds at the boundary and the percentage may exceed 100."""
    at_least = parse_condition_text("hp>=25% of maxhp")
    assert check((at_least,), {"hp": 25, "maxhp": 100}.get) is True
    assert check((at_least,), {"hp": 24, "maxhp": 100}.get) is False
    big = parse_condition_text("hp<=150% of maxhp")
    assert check((big,), {"hp": 150, "maxhp": 100}.get) is True
    assert check((big,), {"hp": 151, "maxhp": 100}.get) is False


@pytest.mark.parametrize(
    "cache",
    [
        {"hp": 5, "maxhp": 0},
        {"hp": 5},
        {"hp": 5, "maxhp": "lots"},
        {"hp": True, "maxhp": 100},
        {"hp": "x", "maxhp": 100},
        {"maxhp": 100},
        {"hp": 5, "maxhp": True},
        {"hp": 5, "maxhp": -10},
    ],
)
def test_percentage_false_cases(cache: dict[str, Any]) -> None:
    """A zero, missing or non-numeric base or value is false, never an error."""
    assert check((parse_condition_text("hp<50% of maxhp"),), cache.get) is False


@pytest.mark.parametrize("text", ["a.b=1", "a.b!=1", "a.b>1", "a.b>=1", "a.b<1", "a.b<=1"])
def test_missing_value_is_false_for_every_operator(text: str) -> None:
    """A missing value fails every operator, and evaluate does not raise."""
    condition = parse_condition_text(text)
    empty: dict[str, Any] = {}
    assert check((condition,), empty.get) is False
    holds, values = evaluate((condition,), empty.get)
    assert holds is False
    assert values == {"a.b": None}


def test_evaluate_returns_values_and_base() -> None:
    """evaluate returns the values it read, base paths included, and all must hold."""
    conditions = (parse_condition_text("hp<50% of maxhp"), parse_condition_text("room.num=5"))
    cache = {"hp": 10, "maxhp": 100, "room": {"num": 5}}
    holds, values = evaluate(conditions, cache.get)
    assert holds is True
    assert values == {"hp": 10, "maxhp": 100, "room.num": 5}
    assert paths(conditions) == ["hp", "maxhp", "room.num"]
    cache["room"] = {"num": 6}
    assert evaluate(conditions, cache.get)[0] is False


def test_paths_are_unique() -> None:
    """Two conditions on one path list it once."""
    conditions = (parse_condition_text("a.b>1"), parse_condition_text("a.b<5"))
    assert paths(conditions) == ["a.b"]


def test_trigger_when_is_unchanged() -> None:
    """The trigger when mapping still refuses a percentage and the shim re-exports."""
    with pytest.raises(ValueError, match="when"):
        parse_conditions({"a": ">50%"})
    assert shim.Condition is Condition
    assert shim.check is check
    assert shim.parse_conditions is parse_conditions
    assert Condition("a.b", ">=", "1.5", 1.5).base is None


LISTS = {
    "r": {
        "details": "safe, questor ,bank",
        "one": "questor",
        "none": "safe,bank",
        "empty": "",
        "lst": ["safe", 5, True],
        "tup": ("a", "b"),
        "num": 5,
        "flag": True,
        "dct": {"questor": 1},
        "nul": None,
    }
}


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("r.details~questor", True),
        ("r.details~safe", True),
        ("r.details~bank", True),
        ("r.details~Questor", False),
        ("r.details~quest", False),
        ("r.one~questor", True),
        ("r.none~questor", False),
        ("r.empty~questor", False),
        ("r.lst~safe", True),
        ("r.lst~5", True),
        ("r.lst~true", True),
        ("r.lst~x", False),
        ("r.tup~b", True),
        ("r.tup~c", False),
        ("r.num~5", False),
        ("r.flag~true", False),
        ("r.dct~questor", False),
        ("r.nul~questor", False),
        ("r.missing~questor", False),
        ("r.details!~questor", False),
        ("r.details!~trainer", True),
        ("r.one!~questor", False),
        ("r.none!~questor", True),
        ("r.empty!~questor", True),
        ("r.lst!~x", True),
        ("r.lst!~safe", False),
        ("r.tup!~c", True),
        ("r.num!~5", False),
        ("r.flag!~true", False),
        ("r.dct!~questor", False),
        ("r.nul!~questor", False),
        ("r.missing!~questor", False),
    ],
)
def test_list_operators(text: str, expected: bool) -> None:
    """``~`` and ``!~`` test list membership; non-list values fail both."""
    assert _holds(text, LISTS) is expected


@pytest.mark.parametrize("text", ["a.b~5% of c", "a.b!~5% of c", "a.b~5%"])
def test_list_operators_refuse_percentage(text: str) -> None:
    """A percentage needs an ordering operator."""
    with pytest.raises(ValueError, match="percentage"):
        parse_condition_text(text)


@pytest.mark.parametrize(
    ("text", "operator", "operand"),
    [("a!~b", "!~", "b"), ("a~b", "~", "b"), ("a!=b", "!=", "b"), ("a ~ b c", "~", "b c")],
)
def test_list_operator_parse_order(text: str, operator: str, operand: str) -> None:
    """The longest operator is read first and the path stops at an operator character."""
    condition = parse_condition_text(text)
    assert (condition.path, condition.operator, condition.operand) == ("a", operator, operand)


@pytest.mark.parametrize("text", ["a~b~c", "a.b~c.d~e"])
def test_tilde_is_not_a_path_character(text: str) -> None:
    """A second ``~`` ends up in the operand, never in the path."""
    assert "~" not in parse_condition_text(text).path


def test_path_with_tilde_is_refused() -> None:
    """A path that holds ``~`` is refused by the trigger form and the text form."""
    with pytest.raises(ValueError, match="when"):
        parse_conditions({"a~b": "=1"})
    with pytest.raises(ValueError, match="when"):
        parse_condition_text("~b=1")


def test_list_operator_needs_operand_in_when() -> None:
    """A trigger ``when`` with ``~`` needs a plain-text operand and works."""
    with pytest.raises(ValueError, match="no operand"):
        parse_conditions({"a.b": "~"})
    conditions = parse_conditions({"a.b": "~x", "a.c": "!~y"})
    shapes = [(c.operator, c.operand, c.base) for c in conditions]
    assert shapes == [("~", "x", None), ("!~", "y", None)]
    assert check(conditions, {"a": {"b": "w, x", "c": "z"}}.get) is True
    assert check(conditions, {"a": {"b": "w", "c": "z"}}.get) is False


def _sources(gmcp: dict[str, Any], state: dict[str, Any]) -> Callable[[str], Any]:
    return source_lookup(lambda key: gmcp.get(key), lambda key: state.get(key))


def test_state_prefix_parses() -> None:
    """A leading state: marks a published value; the path keeps the prefix."""
    condition = parse_condition_text("state:client.mapper.room.current=1234")
    assert condition == Condition("state:client.mapper.room.current", "=", "1234", 1234.0)
    assert parse_condition_text("state:a.b<25% of state:a.c").base == "state:a.c"


@pytest.mark.parametrize(
    "text",
    [
        "state:=1",
        "state:a..b=1",
        "state:state:a.b=1",
        "state:a:b=1",
        "a:b=1",
        "state:a.b<5% of x:y",
    ],
)
def test_bad_state_paths_refused(text: str) -> None:
    with pytest.raises(ValueError, match="when"):
        parse_condition_text(text)


def test_source_lookup_routes_by_prefix() -> None:
    lookup = _sources({"a.b": {"c": 1}}, {"x.y": 7})
    assert check((parse_condition_text("a.b.c=1"),), lookup) is True
    assert check((parse_condition_text("state:x.y=7"),), lookup) is True
    assert check((parse_condition_text("state:a.b.c=1"),), lookup) is False
    assert check((parse_condition_text("x.y=7"),), lookup) is False


def test_missing_state_value_is_false() -> None:
    lookup = _sources({}, {})
    assert check((parse_condition_text("state:x.y!=7"),), lookup) is False


def test_state_percentage_base() -> None:
    lookup = _sources({"hp": 10}, {"max": 100})
    assert check((parse_condition_text("hp<25% of state:max"),), lookup) is True


def test_list_operators_on_published_list() -> None:
    lookup = _sources({}, {"a.tags": ["x", "y"]})
    assert check((parse_condition_text("state:a.tags~x"),), lookup) is True
    assert check((parse_condition_text("state:a.tags~z"),), lookup) is False
    assert check((parse_condition_text("state:a.tags!~z"),), lookup) is True


def test_mapping_when_accepts_state_path_and_refuses_bad_ones() -> None:
    (condition,) = parse_conditions({"state:client.mapper.room.current": "=1234"})
    assert condition == Condition("state:client.mapper.room.current", "=", "1234", 1234.0)
    for path in ("state:a:b", "state:", "state:state:a", "x:a"):
        with pytest.raises(ValueError, match="when"):
            parse_conditions({path: "=1"})
