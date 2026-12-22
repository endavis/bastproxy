# Project: bastproxy
# Filename: tests/plugins/client/aliases/test_aliases_budget.py
#
# File Description: the command budget of the expansions of one typed line (#1126)
#
# By: Bast
"""One typed line may produce at most MAX_COMMANDS commands through its aliases (#1126)."""

from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from bastproxy.plugins.client.aliases.plugin import _aliases as aliases_module
from bastproxy.plugins.client.aliases.plugin._aliases import MAX_COMMANDS

from .conftest import StandIns
from .test_aliases import _plugin
from .test_aliases_input_path import Wired, _type, _wire


def _setup(stand_ins: StandIns, tmp_path: Path) -> Wired:
    return _wire(stand_ins, tmp_path)


def _type_counting(line: str) -> tuple[Any, Any]:
    """Type a line; return the mock that saw the client messages and the one for the log."""
    with (
        patch.object(aliases_module, "SendDataDirectlyToClient") as to_client,
        patch.object(aliases_module, "log_to") as log,
    ):
        _type(line)
    return to_client, log


@pytest.mark.usefixtures("split_regex")
def test_self_doubling_alias_sends_nothing_and_tells_once(
    plugin_stand_ins: StandIns, tmp_path: Path
) -> None:
    """`x = say hi|x|x` sends nothing, tells the client once and logs once."""
    wired = _setup(plugin_stand_ins, tmp_path)
    wired.aliases._api_alias_add("x", "say hi|x|x")
    to_client, log = _type_counting("x")
    assert wired.sent == []
    to_client.assert_called_once()
    assert to_client.call_args.kwargs == {"clients": ["c1"]}
    log.assert_called_once()
    assert wired.history == ["x"]
    assert wired.aliases.session_hits == {}


@pytest.mark.usefixtures("split_regex")
def test_exactly_the_budget_is_sent_in_order(plugin_stand_ins: StandIns, tmp_path: Path) -> None:
    wired = _setup(plugin_stand_ins, tmp_path)
    parts = [f"say {i}" for i in range(MAX_COMMANDS)]
    wired.aliases._api_alias_add("big", "|".join(parts))
    to_client, _ = _type_counting("big")
    assert wired.sent == parts
    to_client.assert_not_called()
    assert wired.history == ["big"]
    assert wired.aliases.session_hits == {"big": 1}


@pytest.mark.usefixtures("split_regex")
def test_one_past_the_budget_sends_nothing(plugin_stand_ins: StandIns, tmp_path: Path) -> None:
    wired = _setup(plugin_stand_ins, tmp_path)
    parts = [f"say {i}" for i in range(MAX_COMMANDS + 1)]
    wired.aliases._api_alias_add("big", "|".join(parts))
    to_client, log = _type_counting("big")
    assert wired.sent == []
    to_client.assert_called_once()
    log.assert_called_once()
    assert wired.aliases.session_hits == {}


@pytest.mark.usefixtures("split_regex")
def test_nested_aliases_count_their_leaves(plugin_stand_ins: StandIns, tmp_path: Path) -> None:
    """Ten aliases of eleven commands each pass the budget; none of the commands is sent."""
    wired = _setup(plugin_stand_ins, tmp_path)
    wired.aliases._api_alias_add("sub", "|".join(["look"] * 11))
    wired.aliases._api_alias_add("top", "|".join(["sub"] * 10))
    to_client, _ = _type_counting("top")
    assert wired.sent == []
    to_client.assert_called_once()


@pytest.mark.usefixtures("split_regex")
def test_indirect_cycle_sends_nothing_and_tells_once(
    plugin_stand_ins: StandIns, tmp_path: Path
) -> None:
    """a -> b|b and b -> a|a is stopped before anything is sent."""
    wired = _setup(plugin_stand_ins, tmp_path)
    wired.aliases._api_alias_add("a", "b|b")
    wired.aliases._api_alias_add("b", "a|a")
    to_client, log = _type_counting("a")
    assert wired.sent == []
    to_client.assert_called_once()
    log.assert_called_once()


@pytest.mark.usefixtures("split_regex")
def test_proxy_commands_count_and_are_not_run_past_the_budget(
    plugin_stand_ins: StandIns, tmp_path: Path
) -> None:
    wired = _setup(plugin_stand_ins, tmp_path)
    wired.aliases._api_alias_add("p", "|".join(["#bp.client.aliases.list"] * (MAX_COMMANDS + 1)))
    to_client, _ = _type_counting("p")
    assert wired.dispatched == []
    to_client.assert_called_once()


@pytest.mark.usefixtures("split_regex")
def test_proxy_commands_within_the_budget_run(plugin_stand_ins: StandIns, tmp_path: Path) -> None:
    wired = _setup(plugin_stand_ins, tmp_path)
    wired.aliases._api_alias_add("p", "|".join(["#bp.client.aliases.list"] * MAX_COMMANDS))
    to_client, _ = _type_counting("p")
    assert len(wired.dispatched) == MAX_COMMANDS
    to_client.assert_not_called()


@pytest.mark.usefixtures("split_regex")
def test_mud_and_proxy_commands_share_the_budget(
    plugin_stand_ins: StandIns, tmp_path: Path
) -> None:
    wired = _setup(plugin_stand_ins, tmp_path)
    wired.aliases._api_alias_add("m", "|".join(["look"] * 60 + ["#bp.client.aliases.list"] * 60))
    to_client, _ = _type_counting("m")
    assert wired.sent == []
    assert wired.dispatched == []
    to_client.assert_called_once()


@pytest.mark.usefixtures("split_regex")
def test_one_typed_line_shares_its_budget(plugin_stand_ins: StandIns, tmp_path: Path) -> None:
    """`look|x|x|y` with 60 commands in x: no alias output is sent, the typed command is."""
    wired = _setup(plugin_stand_ins, tmp_path)
    parts = [f"say {i}" for i in range(60)]
    wired.aliases._api_alias_add("x", "|".join(parts))
    wired.aliases._api_alias_add("y", "smile")
    to_client, _ = _type_counting("look|x|x|y")
    assert wired.sent == ["look"]
    to_client.assert_called_once()


@pytest.mark.usefixtures("split_regex")
def test_each_typed_line_has_its_own_budget(plugin_stand_ins: StandIns, tmp_path: Path) -> None:
    wired = _setup(plugin_stand_ins, tmp_path)
    parts = [f"say {i}" for i in range(60)]
    wired.aliases._api_alias_add("x", "|".join(parts))
    to_client, _ = _type_counting("x")
    _type("x")
    assert wired.sent == parts + parts
    to_client.assert_not_called()


@pytest.mark.usefixtures("split_regex")
def test_in_place_chain_and_plain_commands_are_unchanged(
    plugin_stand_ins: StandIns, tmp_path: Path
) -> None:
    wired = _setup(plugin_stand_ins, tmp_path)
    wired.aliases._api_alias_add("a", "b one")
    wired.aliases._api_alias_add("b", "kill %1")
    wired.aliases._api_alias_add("go", "stand|a two|look")
    _type("a x|go")
    assert wired.sent == ["kill one", "stand", "kill one", "look"]
    assert wired.aliases.session_hits == {"a": 2, "b": 2, "go": 1}
    # the typed line is split first, so each typed command is in the history, not the re-sent parts
    assert wired.history == ["a x", "go"]


@pytest.mark.usefixtures("split_regex")
def test_lines_a_proxy_command_runs_share_the_budget(
    plugin_stand_ins: StandIns, tmp_path: Path
) -> None:
    """Lines made before the budget ran out are dropped too, when a command runs lines again."""
    wired = _setup(plugin_stand_ins, tmp_path)
    passes = 33

    class Dispatched(list[str]):
        """Run an alias a number of times for each dispatched command, as loop does."""

        def append(self, command: str) -> None:
            super().append(command)
            for _ in range(passes):
                wired.aliases.api("plugins.core.commands:command.line.run")(
                    "three", show_in_history=False
                )

    wired.dispatched = Dispatched()
    wired.aliases._api_alias_add("three", "one|two|and three")
    wired.aliases._api_alias_add("go", "#bp.client.loop.run")
    to_client, _ = _type_counting("go")
    assert wired.sent == ["one", "two", "and three"] * passes
    to_client.assert_not_called()

    wired.connection.sent.clear()
    passes = 34
    to_client, _ = _type_counting("go")
    assert wired.sent == []
    to_client.assert_called_once()


def _add(tmp_path: Path, name: str, expansion: list[str]) -> list[str]:
    args = {"name": name, "expansion": expansion, "group": "", "disabled": False}
    plugin = _plugin(tmp_path, args)
    result = plugin._command_add()
    assert result.success is True
    assert name in plugin.aliases
    return [str(m) for m in result.message]


def test_add_warns_when_the_expansion_names_itself(tmp_path: Path) -> None:
    messages = _add(tmp_path, "x", ["say", "hi||x||x"])
    assert messages[0] == "alias x set"
    assert len(messages) == 2
    assert "warning" in messages[1]
    assert str(MAX_COMMANDS) in messages[1]


@pytest.mark.parametrize("expansion", [["x"], ["look||x", "now"], ["x", "%1"]])
def test_add_warns_for_a_command_word_in_any_part(tmp_path: Path, expansion: list[str]) -> None:
    assert len(_add(tmp_path, "x", expansion)) == 2


@pytest.mark.parametrize("expansion", [["say", "x"], ["xray"], ["look||say", "x"], ["kill", "%1"]])
def test_add_does_not_warn_when_the_name_is_not_a_command_word(
    tmp_path: Path, expansion: list[str]
) -> None:
    assert _add(tmp_path, "x", expansion) == ["alias x set"]
