"""These pin behaviour of the browser output blanking ahead of a refactor."""
from __future__ import annotations

from host_access import browser_output_blanking as blanking


def test_a_saved_value_starting_inside_a_snapshot_ref_is_cut_after_the_ref_and_the_ref_stays():
    text = "- button [ref=e5] [disabled]"
    assert blanking.blank(text, ["e5] [disabled"], snapshot=True) == "- button [ref=e5][hidden]]"
    assert blanking.blank(text, ["e5] [disabled"]) == "- button [ref=[hidden]]"


def test_a_saved_value_ending_inside_a_snapshot_ref_is_cut_before_the_ref_and_the_ref_stays():
    text = '- link "label" [ref=e5]'
    assert blanking.blank(text, ['"label" [ref=e'], snapshot=True) == "- link [hidden][ref=e5]"
    assert blanking.blank(text, ['"label" [ref=e']) == "- link [hidden]5]"


def test_a_saved_value_covering_a_whole_snapshot_ref_is_hidden_around_it():
    assert blanking.blank('- link "label" [ref=e5]', ['"label" [ref=e5]'], snapshot=True) == "- link [hidden][ref=e5]"
