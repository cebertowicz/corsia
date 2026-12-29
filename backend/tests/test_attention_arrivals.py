"""What a lead reads of the asks that arrived: ``attention_rank`` read with ``arrivals: true``.

The notes are written by the runner's own sweep and the asks by their real producers.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from core.token_estimation import _estimate_tokens
from core.tool_result_projection import HARNESS_TOOL_RESULT_BUDGET_TOKENS
from plans import ask_arrivals, service
from prompts import ask_review as text
from tests.test_agent_later_asks import PERSON, _node_op
from tests.test_ask_review import sweep  # noqa: F401
from tests.test_attention_review_pages import _keys, _tasks
from tests.test_conductor_api_words import USER, scene  # noqa: F401
from tests.test_instruction_owners import workspace  # noqa: F401
from tests.test_later_pile_lead import WHY, _day, _draft, _due, _shown, rank  # noqa: F401
from tests.test_later_pile_places import db, person  # noqa: F401


def _arrivals(rank, page=None) -> str:  # noqa: F811
    return rank("read", arrivals=True, page=page)


def _read_all(rank) -> list[str]:  # noqa: F811
    pages: list[str] = []
    while not pages or not pages[-1].endswith(text.PAGE_LAST):
        pages.append(_arrivals(rank))
        assert len(pages) < 200 and not pages[-1].startswith("Error")
    return pages


def _asks(pages: list[str]) -> list[str]:
    return [key.split("@")[0] for page in pages for key in _keys(page)]


def _notes(db, lead="lead"):  # noqa: F811
    return [(row["summary"], json.loads(row["details_json"])) for row in db.execute(
        "SELECT summary, details_json FROM context_change_journal WHERE object_kind='thread_context'"
        " AND object_id=? AND json_extract(details_json,'$.kind')='activity_rank' ORDER BY seq", (lead,))]


def _done(db, key: str) -> None:  # noqa: F811
    _node_op(db, service.ensure_plan("thread", "owner", db=db).id, key.split(":")[1], "mark_done", PERSON)


def test_a_burst_the_note_cannot_name_all_reaches_the_read_with_its_text(db, sweep, rank):  # noqa: F811
    keys = _tasks(db, 20)
    sweep()
    [(summary, details)] = _notes(db)
    assert summary.endswith(f"when you next work through Activity. {text.ARRIVALS_NOTE}")
    assert sum(key in summary for key in keys) < 20 and sorted(details["new_keys"]) == sorted(keys)
    first, *rest = pages = _read_all(rank)
    assert "\nPriorities (page 1 of " in first and "1. Ship the release" in first
    assert first.endswith("next page: 2 (not done: call attention_rank read with arrivals: true again)")
    assert _asks(rest) == keys
    assert all(f"Reason {n}. word" in "\n".join(rest) for n in range(20))
    assert all(_estimate_tokens(page) <= HARNESS_TOOL_RESULT_BUDGET_TOKENS for page in pages)
    assert _arrivals(rank) == "No new items since your last arrivals read."


def test_the_next_read_holds_only_what_came_since(db, sweep, rank):  # noqa: F811
    _tasks(db, 2)
    sweep()
    _read_all(rank)
    new = _tasks(db, 1)
    assert _arrivals(rank) == text.NO_ARRIVALS  # no note has named it yet
    sweep(minutes=1)
    assert _asks(_read_all(rank)) == new


def test_a_note_that_lands_during_a_read_joins_the_next_one(db, sweep, rank):  # noqa: F811
    keys = _tasks(db, 3)
    sweep()
    _arrivals(rank)
    late = _tasks(db, 1)
    sweep(minutes=1)
    assert _asks(_read_all(rank)) == keys
    assert _asks(_read_all(rank)) == late


def test_asks_that_left_are_named_once_and_never_judged(db, sweep, rank):  # noqa: F811
    stays, leaves = _tasks(db, 2)
    sweep()
    _done(db, leaves)
    last = _read_all(rank)[-1]
    assert _asks([last]) == [stays]
    assert last.endswith(f"\nNo longer waiting on the person: {leaves}\nlast page")
    [only] = _tasks(db, 1)
    sweep(minutes=1)
    _done(db, only)
    [page] = _read_all(rank)  # nothing to judge, so no priorities to read first
    assert "Priorities" not in page and page.endswith(f"No longer waiting on the person: {only}\nlast page")


def test_place_says_to_go_on_until_the_last_page_and_set_never_waits(db, sweep, rank):  # noqa: F811
    [key, *_] = _tasks(db, 2)
    sweep()
    _arrivals(rank)
    assert rank("place", key=_shown(rank, key), place="later", reason=WHY) == (
        f"Placed: {key} is in Later. Continue with read with arrivals: true.")
    assert rank("set", items=[{"key": key, "reason": "First"}]).startswith("Ranked 1")
    page = _arrivals(rank)
    assert f"Later (you set this aside: {WHY})" in page and page.endswith(text.PAGE_LAST)
    assert rank("place", key=_shown(rank, key), place="clear").endswith("(now in Today).")


def test_a_page_read_again_is_the_same_and_one_too_far_is_refused(db, sweep, rank):  # noqa: F811
    _tasks(db, 60)
    sweep()
    _arrivals(rank)
    second = _arrivals(rank)
    _arrivals(rank)
    assert _keys(_arrivals(rank, page=2)) == _keys(second)
    assert _arrivals(rank, page=9) == text.PAGE_AHEAD.format(page=9, next=4)


def test_a_draft_that_cannot_be_read_is_named_nowhere(db, sweep, rank):  # noqa: F811
    """It is this lead's and still waiting, so neither line at the end of the read is true of it."""
    [key], draft = _tasks(db, 1), _draft(db, b"\xff\xfe\x00")
    sweep()
    pages = _read_all(rank)
    assert _asks(pages) == [key] and draft not in "\n".join(pages)


def test_a_draft_that_could_not_be_read_is_shown_once_it_can(db, sweep, rank):  # noqa: F811
    """Its note is behind the read by then, so the read itself still owes it."""
    from infra import config

    [key], draft = _tasks(db, 1), _draft(db, b"\xff\xfe\x00")
    sweep()
    assert _asks(_read_all(rank)) == [key]
    assert _arrivals(rank) == _arrivals(rank) == text.NO_ARRIVALS
    note = Path(config.WORKSPACE) / "drafts" / "note.eml"
    note.write_bytes(b"To: a@example.com\nSubject: Hi\n\nHello")
    pages = _read_all(rank)
    assert _asks(pages) == [draft] and 'text: "Hello"' in "\n".join(pages)
    assert _arrivals(rank) == text.NO_ARRIVALS


@pytest.mark.parametrize("left", ["asks", "notes"])
def test_a_draft_that_opens_mid_read_is_shown_before_the_read_ends(db, sweep, rank, left):  # noqa: F811
    """Its own place is behind the pages already read by then, and the journal cursor moves with the last page."""
    from infra import config

    draft, keys = _draft(db, b"\xff\xfe\x00"), _tasks(db, 60 if left == "asks" else 1)
    sweep()
    if left == "notes":  # enough asks that have gone to fill pages of their own after the asks
        [(_, details)] = _notes(db)
        gone = [f"task:{n:032x}" for n in range(900)]
        db.execute("UPDATE context_change_journal SET details_json=? WHERE json_extract(details_json,'$.kind')='activity_rank'",
                   (json.dumps({**details, "new_keys": [*details["new_keys"], *gone]}),))
        db.commit()
    section = {"asks": "1", "notes": "2"}[left]
    pages = [_arrivals(rank)]
    while _stored(db).under_way("lead")["marks"][-1][0][0] != section or len(pages) < 2:
        pages.append(_arrivals(rank))
    assert draft not in _asks(pages) and _stored(db).arrivals_upto is None
    (Path(config.WORKSPACE) / "drafts" / "note.eml").write_bytes(b"To: a@example.com\nSubject: Hi\n\nHello")
    pages += _read_all(rank)
    assert _asks(pages) == [*keys, draft] and '"Hello"' in pages[-1]
    assert _stored(db).arrivals_upto and _arrivals(rank) == text.NO_ARRIVALS


def _stored(db) -> ask_arrivals.Arrivals:  # noqa: F811
    return ask_arrivals.stored(db, "user", "project")


def test_a_lead_without_a_priorities_file_is_not_asked_to_judge(db, sweep, rank):  # noqa: F811
    _tasks(db, 1)
    sweep.priorities.unlink()
    sweep()
    assert text.ARRIVALS_NOTE not in _notes(db)[0][0]
    assert _arrivals(rank) == text.NO_PRIORITIES
    sweep.save_priorities()
    assert len(_asks(_read_all(rank))) == 1  # still there once there is something to judge by


def test_a_priorities_file_that_cannot_be_opened_changes_nothing(db, sweep, rank):  # noqa: F811
    _tasks(db, 1)
    sweep()
    sweep.priorities.write_bytes(b"\xff\xfe\x00 not text")
    assert _arrivals(rank) == text.ARRIVALS_FAILED.format(page=1, cause="a priorities file could not be opened")
    assert ask_arrivals.stored(db, "user", "project") == ask_arrivals.Arrivals()


def test_a_new_lead_starts_its_own_read(db, sweep, rank):  # noqa: F811
    _tasks(db, 1)
    sweep()
    _arrivals(rank)
    read = ask_arrivals.stored(db, "user", "project")
    assert read.under_way("lead") and read.under_way("owner") is None


@pytest.mark.parametrize("sealed", [False, True])
def test_another_leads_ask_and_a_withheld_one_are_not_this_leads_to_place(scene, sealed):  # noqa: F811
    """The workspace note names every project's asks; a project with its own conductor places its own."""
    from infra import config
    from infra.passive_changes import append_thread_context_note
    from registry.priorities_ownership import agent_priorities_files
    from tests.test_conductor_api_words import _cloud_off
    from tools.attention_arrivals import read_arrivals
    from tools.attention_review import listed

    db = scene["db"]
    if sealed:
        db.execute("UPDATE projects SET conductor_thread_id=NULL")
        _cloud_off(db)
    keys = sorted(row["key"] for row in listed(db, USER, None))
    db.execute("INSERT INTO activity_rank_nudges(user_id,scope,last_enqueued_at) VALUES (?,'workspace','2026-01-01')",
               (USER,))
    append_thread_context_note(db, thread_id="agent", summary="new",
                               details=ask_arrivals.note_details("workspace", keys))
    db.commit()
    file = agent_priorities_files("agent", workspace=Path(config.WORKSPACE), db=db)[0]
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text("1. Ship the release\n")
    pages = []
    while not pages or not pages[-1].endswith(text.PAGE_LAST):
        pages.append(read_arrivals(db, "agent", USER, None, "workspace", None))
        assert len(pages) < 9
    others = pages[-1].split("Not yours to place: ")[1].split("\n")[0].split(", ")
    assert sorted([*_asks(pages), *others]) == keys and "No longer waiting" not in pages[-1]
    assert "SEALED" not in "\n".join(pages) if sealed else _asks(pages) == []


def test_every_lead_side_written_names_its_author(db, sweep, rank):  # noqa: F811
    """A reader is judged by who wrote the note (``written_by``), so a note with no author would pass unjudged."""
    [aside, forward, back] = _tasks(db, 3)
    _due(db, forward, _day(9))
    for key, place in ((aside, "later"), (forward, "today"), (back, "later")):
        assert rank("place", key=_shown(rank, key), place=place, reason=WHY).startswith("Placed: ")
    rank("place", key=_shown(rank, back), place="clear")
    rows = db.execute("SELECT ask_key, lead_reason, lead_id FROM ask_places").fetchall()
    assert {row["ask_key"]: row["lead_id"] for row in rows if row["lead_reason"]} == {aside: "lead", forward: "lead"}
    assert not [row for row in rows if bool(row["lead_reason"]) != bool(row["lead_id"])]
