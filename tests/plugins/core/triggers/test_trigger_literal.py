"""The literal prefilter: the text a pattern needs, and the matching it skips (#1137)."""

# Standard Library
import logging
import time

# Third Party
import pytest
import regex as re
from hypothesis import example, given
from hypothesis import strategies as st

# Project
from bastproxy.plugins.core.triggers.plugin._literal import literal_for, required_literal
from bastproxy.plugins.core.triggers.plugin._waiters import MATCH_TIMEOUT

from .conftest import RED_ANSI, RESET_ANSI, Harness

# A pattern the regex module really cannot finish on a long run of "a" (checked in the test)
CATASTROPHIC = r"(a|aa)+bc"
CATASTROPHIC_LINE = "a" * 40 + "cbc"


@pytest.mark.parametrize(
    ("pattern", "expected"),
    [
        (r"^You are hungry\.$", "You are hungry."),
        (r"^Your (?P<attack>\w+) hits mob5 for (?P<n>\d+) damage\.$", " hits mob5 for "),
        (r"^abc\d+ defgh", " defgh"),
        (r"abc", "abc"),
        (r"ab+c", "ab"),  # the "b" is mandatory, but "c" is not adjacent to it
        (r"abc?", "ab"),  # "c" is optional
        (r"ab{2}cd", "ab"),
        (r"abc{0,2}", "ab"),
        (r"x*abc", "abc"),
        (r"[ab]cdef", "cdef"),
        (r"(?:xx)yzzy", "yzzy"),
    ],
)
def test_expected_literals(pattern: str, expected: str) -> None:
    assert required_literal(pattern) == expected


@pytest.mark.parametrize(
    "pattern",
    [
        r"foo|bar",  # top-level alternation
        r"(?i)foobar",  # inline flag
        r"foo(?i:bar)baz(?-i)",  # flag syntax anywhere
        r"foobar(?R)?",
        r"(foo){e<=1}bar",  # fuzzy
        r"foo{e<=1}",
        r"\Lfoo",  # other escapes
        r"foo\nbar",
        r"foo\1bar",
        r"[[:alpha:]]foobar",  # POSIX class
        r"(foobar",  # unbalanced
        r"foobar)",
        r"[foobar",
        r"a",  # too short to be worth a check
        r"\w+\d*",
    ],
)
def test_gives_up_on_anything_doubtful(pattern: str) -> None:
    assert required_literal(pattern) is None


def test_gives_up_on_a_compile_flag() -> None:
    assert required_literal("foobar") == "foobar"
    assert required_literal("foobar", int(re.UNICODE) | int(re.V0) | int(re.IGNORECASE)) is None
    assert literal_for(re.compile("foobar", re.IGNORECASE)) is None
    assert literal_for(re.compile("foobar", re.VERBOSE)) is None
    assert literal_for(re.compile("foobar", re.V1)) is None
    assert literal_for(re.compile("foobar")) == "foobar"


def test_stand_in_without_a_pattern_gives_none() -> None:
    assert literal_for(object()) is None


ATOMS = st.one_of(
    st.sampled_from(list("abc ")),
    st.sampled_from([r"\.", r"\-", r"\d", r"\w", r"\s", r"\b", ".", "^", "$"]),
    st.sampled_from(["[ab]", "[^a]", "[]a]", "(a|b)", "(?:ab)", "(?=a)", "(?!b)", "(?P<n>a+)"]),
)
QUANTS = st.sampled_from(["", "", "", "?", "*", "+", "{2}", "{0,2}", "{1,}", "+?", "*+", "??"])
PIECES = st.tuples(ATOMS, QUANTS).map("".join)
PATTERNS = st.lists(PIECES, min_size=1, max_size=8).map("".join)
# an occasional top-level alternation or inline flag, which must give None
ODD = st.sampled_from(["a|bc", "(?i)ab", "a{e<=1}", "(?x) a b", r"\Aab", "ab(?#c)cd"])
LINES = st.text(alphabet="abc .-1", max_size=14)


@pytest.mark.property
@given(pattern=st.one_of(PATTERNS, ODD, st.tuples(PATTERNS, PATTERNS).map("|".join)), line=LINES)
@example(pattern="ab+c", line="abbc")
@example(pattern="abc?", line="ab")
@example(pattern="ab{0,2}c", line="ac")
@example(pattern="a|bc", line="a")
def test_a_match_always_contains_the_literal(pattern: str, line: str) -> None:
    """Invariant: when the regex matches, the extracted text is in the line."""
    try:
        compiled = re.compile(pattern)
    except re.error:
        return
    found = literal_for(compiled)
    if found is not None and compiled.match(line) is not None:
        assert found in line


@pytest.mark.property
@given(
    words=st.lists(st.text(alphabet="abcxyz", min_size=1, max_size=5), min_size=1, max_size=4),
)
def test_a_plain_run_of_text_is_found_whole(words: list[str]) -> None:
    """Non-vacuous: a pattern of only literal text returns that text."""
    text = " ".join(words)
    expected = text if len(text) >= 2 else None
    assert required_literal(text) == expected


def test_literal_is_set_from_the_pattern_and_follows_an_update(harness: Harness) -> None:
    harness.add("t", r"^You are hungry\.$")
    item = harness.item("t")
    assert item.literal == "You are hungry."
    harness._api_trigger_update("t", {"regex": r"^(?P<x>\w+) goes north$"})
    assert item.literal == " goes north"
    harness._api_trigger_update("t", {"regex": r"^a|b"})
    assert item.literal is None


def test_line_without_the_literal_is_not_matched_and_one_with_it_is(harness: Harness) -> None:
    harness.add("t", r"^You are hungry\.$")
    assert harness.send("The sky is blue") == []
    assert harness.send("You are hungry.") == ["t"]
    assert harness.item("t").hits == 1


def test_matchcolor_checks_the_coloured_text(harness: Harness) -> None:
    harness.add("plain", r"^WARNING here")
    harness.add("color", r"^@rWARNING here", matchcolor=True)
    assert harness.item("color").literal == "@rWARNING here"
    colored = f"{RED_ANSI}WARNING here{RESET_ANSI}"
    # the plain variant has no colour code, the coloured variant is not what "plain" sees
    assert harness.send("WARNING here", ansi=colored) == ["plain", "color"]
    assert harness.send("WARNING here") == ["plain"]


def test_priority_stopevaluating_and_hits_are_unchanged(harness: Harness) -> None:
    harness.add("late", r"^go north", priority=20)
    harness.add("skip", r"^go east", priority=5)
    harness.add("first", r"^go north", priority=10, stopevaluating=True)
    harness.add("never", r"^go north", priority=30)
    assert harness.send("go north") == ["first"]
    assert harness.send("go east") == ["skip"]
    assert [harness.item(n).hits for n in ("late", "skip", "first", "never")] == [0, 1, 1, 0]


def test_disable_enable_and_re_registration(harness: Harness) -> None:
    harness.add("t", r"^go north")
    harness._api_trigger_toggle_enable("t", False)
    assert harness.send("go north") == []
    harness._api_trigger_toggle_enable("t", True)
    assert harness.send("go north") == ["t"]
    harness._api_trigger_remove("t")
    harness.add("t", r"^go south")
    assert harness.send("go north") == []
    assert harness.send("go south") == ["t"]


def test_the_catastrophic_pattern_really_times_out_in_the_regex_module() -> None:
    compiled = re.compile(CATASTROPHIC)
    started = time.perf_counter()
    with pytest.raises(TimeoutError):
        compiled.match(CATASTROPHIC_LINE, timeout=MATCH_TIMEOUT)
    assert time.perf_counter() - started < 5


def test_a_catastrophic_pattern_still_times_out_when_the_literal_is_present(
    harness: Harness,
) -> None:
    harness.add("slow", CATASTROPHIC, priority=1)
    harness.add("after", r"^a+c", priority=2)
    assert harness.item("slow").literal == "bc"
    started = time.perf_counter()
    assert harness.send(CATASTROPHIC_LINE) == ["after"]
    assert time.perf_counter() - started < 5
    harness.send(CATASTROPHIC_LINE)
    warned = [c for c in harness.logged if len(c) > 1 and c[1] == logging.WARNING]
    assert len(warned) == 1
    assert harness.item("slow").trigger_id in warned[0]
    assert harness.errors() == []


def test_a_catastrophic_pattern_is_skipped_when_the_literal_is_absent(harness: Harness) -> None:
    harness.add("slow", CATASTROPHIC)
    assert harness.send("a" * 40 + "c") == []
    assert [c for c in harness.logged if len(c) > 1 and c[1] == logging.WARNING] == []
