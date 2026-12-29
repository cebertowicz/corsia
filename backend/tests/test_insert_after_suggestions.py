"""Insertion suggestions preserve their quoted anchor and each independent fact."""

import sqlite3

import pytest

from doceditor.comment_action_errors import CommentActionError
from doceditor.comment_actions import applied_text, suggestion_span
from doceditor.comment_batch_actions import _batch_text, _reread_open
from doceditor.comment_validation import validate_create


def row(identifier, text, created):
    return {"id": identifier, "anchor_text": "Heading", "from_off": 0, "to_off": 7,
            "anchor_prefix": "", "anchor_suffix": "\n", "replacement": text,
            "insert_after": True, "created_at": created, "author_thread_id": "agent",
            "_accepted_insertions": []}


def test_insert_validation_and_staleness():
    args = dict(body=None, parent_id=None, review=False, quote="Heading", replacement="Heading",
                doc_path="doc.md", artifact_id=None, insert_after=True)
    assert validate_create(**args) == ""
    with pytest.raises(CommentActionError, match="stale|no longer"):
        suggestion_span(row("one", " fact", "1"), "Changed\n")
    with pytest.raises(CommentActionError):
        validate_create(**{**args, "replacement": None})
    for empty in ("", " \n\t"):
        with pytest.raises(CommentActionError, match="Provide text to insert"):
            validate_create(**{**args, "replacement": empty})
    with pytest.raises(CommentActionError, match="insertion follows"):
        validate_create(**{**args, "review": True})


def test_insert_batch_preserves_order_and_heading():
    rows = [row("a", " one", "1"), row("b", " two", "2")]
    text, accepted, skipped = _batch_text(rows, "Heading\n")
    assert text == "Heading one two\n"
    assert accepted == ["a", "b"]
    assert skipped == []


def test_batch_skips_insertion_whose_anchor_overlaps_replacement():
    insertion = row("b", " fact", "2")
    replacement = {**row("a", "New heading", "1"), "insert_after": False}
    text, accepted, skipped = _batch_text([replacement, insertion], "Heading\n")
    assert text == "New heading\n"
    assert accepted == ["a"]
    assert [item["id"] for item in skipped] == ["b"]


def test_single_insert_skips_accepted_older_sibling():
    first = row("a", " one", "1")
    second = row("b", " two", "2")
    second["_accepted_insertions"] = [first]
    assert applied_text(first, "Heading\n") == "Heading one\n"
    assert applied_text(second, "Heading one\n") == "Heading one two\n"
    assert applied_text(first, "Heading two\n") == "Heading one two\n"


@pytest.mark.parametrize("stored", [(0, 7), (7, 11), (2, 9), (None, None)])
def test_accepted_sibling_counts_wherever_its_place_is_stored(stored):
    """On its quote, on its added text, out of date, or missing."""
    second = row("b", " two", "2")
    second["_accepted_insertions"] = [{**row("a", " one", "1"), "from_off": stored[0], "to_off": stored[1]}]
    assert applied_text(second, "Heading one\n") == "Heading one two\n"


def test_sibling_accepted_at_another_occurrence_of_the_quote_is_not_counted():
    """The same words already stood after the first heading; the accepted ones stand after the second."""
    text = "Heading one\nBetween\nHeading one\n"
    other = {**row("a", " one", "1"), "from_off": 20, "to_off": 27,
             "anchor_prefix": "Between\n", "anchor_suffix": "\n"}
    second = {**row("b", " two", "2"), "anchor_suffix": " one\nBetween", "_accepted_insertions": [other]}
    assert applied_text(second, text) == "Heading two one\nBetween\nHeading one\n"


def test_the_added_words_standing_elsewhere_do_not_hide_the_sibling():
    """The same words already had a line of their own above the quote."""
    place = {"from_off": 5, "to_off": 12, "anchor_prefix": " one\n"}
    second = {**row("b", " two", "2"), **place, "_accepted_insertions": [{**row("a", " one", "1"), **place}]}
    assert applied_text(second, " one\nHeading one\n") == " one\nHeading one two\n"


def test_words_that_only_look_like_a_removed_sibling_are_not_counted():
    """The sibling was accepted after the second heading and taken out again; the first heading always had these words."""
    text = "Heading one\nBetween\nHeading\n"
    other = {**row("a", " one", "1"), "from_off": 20, "to_off": 27, "anchor_prefix": "Between\n"}
    second = {**row("b", " two", "2"), "anchor_suffix": " one\nBetween", "_accepted_insertions": [other]}
    assert applied_text(second, text) == "Heading two one\nBetween\nHeading\n"


def test_open_older_sibling_does_not_split_an_accepted_one_it_prefixes():
    db = sqlite3.connect(":memory:")
    db.row_factory = sqlite3.Row
    columns = ("id", "artifact_id", "parent_id", "anchor_text", "from_off", "to_off", "anchor_prefix", "anchor_suffix",
               "replacement", "insert_after", "created_at", "decision", "resolved", "review", "anchor_moves")
    db.execute(f"CREATE TABLE doc_comments ({', '.join(columns)})")
    for identifier, text, created, decision in (("a", " t", "1", None), ("b", " two", "2", "accepted"), ("c", " three", "3", None)):
        db.execute(f"INSERT INTO doc_comments VALUES ({','.join('?' * len(columns))})",
                   (identifier, "doc", None, "Heading", 0, 7, "", "\n", text, 1, created, decision, 0, 0, 0))
    (third,) = _reread_open(db, "doc", [{"id": "c"}])
    assert [sibling["id"] for sibling in third["_accepted_insertions"]] == ["b"]
    assert applied_text(third, "Heading two\n") == "Heading two three\n"


def test_applied_text_requires_the_sibling_list():
    unloaded = row("a", " one", "1")
    del unloaded["_accepted_insertions"]
    with pytest.raises(KeyError):
        applied_text(unloaded, "Heading\n")


def test_overlap_allows_shared_point_but_refuses_insertion_inside_replacement(monkeypatch):
    from doceditor import suggestion_overlap

    existing = row("a", " one", "1")
    existing.update(parent_id=None, decision=None, resolved=False, author="agent")
    monkeypatch.setattr(suggestion_overlap, "anchored_threads", lambda *args, **kwargs: ([existing], True))
    suggestion_overlap.check_agent_suggestion_fits(None, "doc", "file", 0, 7, insert_after=True)
    with pytest.raises(CommentActionError, match="overlaps"):
        suggestion_overlap.check_agent_suggestion_fits(None, "doc", "file", 0, 10)
    existing.update(insert_after=False, from_off=0, to_off=10)
    with pytest.raises(CommentActionError, match="overlaps"):
        suggestion_overlap.check_agent_suggestion_fits(None, "doc", "file", 0, 7, insert_after=True)


def test_streamed_preview_moves_from_quote_to_insert_point():
    from types import SimpleNamespace
    from doceditor.live_preview_args import ArgScanner
    from doceditor.live_preview_comments import project_comment

    scanner = ArgScanner()
    scanner.feed('{"quote":"Heading","replacement":" one",')
    slots = {}
    _, first = project_comment(scanner, SimpleNamespace(ranges={}), "Heading\n", slots)
    assert (first[0]["from"], first[0]["to"]) == (0, 7)
    scanner.feed('"insert_after":true}')
    _, second = project_comment(scanner, SimpleNamespace(ranges={}), "Heading\n", slots)
    assert (second[0]["from"], second[0]["to"]) == (7, 7)


def test_lost_anchor_is_not_mistaken_for_an_applied_insertion():
    from doceditor.feedback_suggestion_decisions import _named
    from doceditor.suggestion_stranding import _applied

    suggestion = row("one", " one", "1")
    assert not _applied(suggestion, " one\n")
    assert _named(suggestion) == "“one” (one)"
