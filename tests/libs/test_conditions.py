# Project: bastproxy
# Filename: tests/libs/test_conditions.py
#
# File Description: Tests for the shared GMCP condition module
#
# By: Bast
"""Unit tests for `bastproxy.libs.conditions` (issue #1007)."""

from typing import Any

import pytest

from bastproxy.libs.conditions import (
    Condition,
    check,
    evaluate,
    parse_condition_text,
    parse_conditions,
    paths,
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
        parse_condition_text("state:x.y=1")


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
