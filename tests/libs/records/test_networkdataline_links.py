"""Links in a proxy output line live beside the text and never on a MUD line (#960)."""

import pytest

from bastproxy.libs.outputlink import LinkedText, OutputLink, link_line
from bastproxy.libs.records import NetworkData, NetworkDataLine, Originated

from .conftest import StandIns


def _linked() -> LinkedText:
    return link_line("Go to ", OutputLink("room 12", "x.goto", ["12"]))


def test_an_internal_line_keeps_the_anchors_and_a_plain_str() -> None:
    line = NetworkDataLine(_linked())
    assert type(line.line) is str
    assert line.line == "Go to room 12"
    assert line.links == _linked().links


def test_a_mud_line_has_no_links() -> None:
    line = NetworkDataLine(_linked(), originated=Originated.MUD)
    assert line.links == ()
    assert type(line.line) is str


def test_a_plain_line_has_no_links() -> None:
    assert NetworkDataLine("Go to room 12").links == ()
    assert NetworkDataLine("Go to room 12", originated=Originated.CLIENT).links == ()


def test_network_data_keeps_the_links() -> None:
    data = NetworkData([NetworkDataLine(_linked())])
    assert data[0].links == _linked().links


def test_links_are_frozen_by_the_lock() -> None:
    line = NetworkDataLine(_linked())
    line.tracking_lock()
    with pytest.raises(RuntimeError):
        line.links = ()


def test_format_leaves_no_command_in_the_text(plugin_stand_ins: StandIns) -> None:
    line = NetworkDataLine(_linked(), preamble=False)
    line.format()
    assert "Go to room 12" in line.line
    assert "x.goto" not in line.line
    assert line.links == _linked().links


def test_the_summary_has_no_command() -> None:
    summary = NetworkDataLine(_linked()).one_line_summary()
    assert "Go to room 12" in summary
    assert "x.goto" not in summary
