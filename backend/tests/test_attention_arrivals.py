"""What a lead reads of the asks that arrived: ``attention_rank`` read with ``arrivals: true``.

The notes are written by the runner's own sweep and the asks by their real producers.
"""

from __future__ import annotations

import json
import os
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
from tests.test_later_pile_lead import WHY, _day, _draft, _due, _shown, rank, unreadable_drafts  # noqa: F401
from tests.test_later_pile_places import db, person  # noqa: F401


@pytest.fixture
def log_warnings():
    from loguru import logger

    lines: list[str] = []
    sink = logger.add(lambda message: lines.append(message.record["message"]), level="WARNING")
    yield lines
    logger.remove(sink)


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


def test_a_draft_is_never_on_the_new_items_page(db, sweep, rank, unreadable_drafts):  # noqa: F811
    unreadable_drafts()
    """It is this lead's list and still waiting, so neither line at the end of the read is true of it."""
    [key], draft = _tasks(db, 1), _draft(db)
    sweep()
    assert draft in _notes(db)[0][1]["new_keys"]
    pages = _read_all(rank)
    assert _asks(pages) == [key] and draft not in "\n".join(pages)


def test_a_draft_in_a_closed_folder_costs_nobody_their_list(db, sweep, rank, log_warnings):  # noqa: F811
    """A really closed folder, and a draft no document stands for, whose file is checked on every read."""
    from infra import config

    if os.geteuid() == 0:
        pytest.skip("root opens any folder")
    [key], draft = _tasks(db, 1), _draft(db)
    folder = Path(config.WORKSPACE) / "drafts"
    folder.chmod(0)
    try:
        assert sweep() == ["lead"]
        assert _asks(_read_all(rank)) == [key]
        priorities, asks = rank("read", review=True), rank("read", review=True)
        assert "1. Ship the release" in priorities and _asks([asks]) == [key] and asks.endswith(text.PAGE_LAST)
        assert rank("place", key=_shown(rank, key), place="later", reason=WHY) == f"Placed: {key} is in Later."
        answer = rank.client.get("/api/attention/queue?view=activity")
        assert answer.status_code == 200 and [item["key"] for item in answer.json()["items"]] == [key]
    finally:
        folder.chmod(0o700)
    said = f"activity draft {draft.split(':')[1]}: its file could not be checked (PermissionError)"
    assert {line for line in log_warnings if "draft" in line} == {said}
    assert draft in [item["key"] for item in rank.client.get("/api/attention/queue?view=activity").json()["items"]]


def test_new_items_are_noted_when_the_priorities_folder_is_closed(
    db, sweep, rank, monkeypatch, log_warnings,  # noqa: F811
):
    """The lead hears that its file can't be opened, never that it has none."""
    from automation.continuation.sources import activity_ranking

    if os.geteuid() == 0:
        pytest.skip("root opens any folder")
    failed: list[tuple] = []
    monkeypatch.setattr(activity_ranking.logger, "exception", lambda *args: failed.append(args))
    [key] = _tasks(db, 1)
    folder = sweep.priorities.parent
    folder.chmod(0)
    try:
        assert sweep() == [] and sweep(minutes=1) == []
        assert "a priorities file could not be opened" in _arrivals(rank)
    finally:
        folder.chmod(0o700)
    [(summary, details)] = _notes(db)
    assert details["new_keys"] == [key] and text.ARRIVALS_NOTE not in summary
    assert [args[1] for args in failed] == ["project"]  # the review's own check, logged once
    assert len([line for line in log_warnings if "does not ask for judging" in line]) == 1


@pytest.mark.parametrize("closed", ["every agent's folder", "the lead's", "the project's", "a file", "not text"])
def test_a_lead_never_judges_by_the_priorities_it_can_open_alone(
    db, sweep, rank, monkeypatch, log_warnings, closed,  # noqa: F811
):
    """The project and the lead each have a file and one can't be opened, whichever comes first."""
    from automation.continuation.sources import activity_ranking
    from infra import config
    from registry.priorities_ownership import agent_priorities_files

    if os.geteuid() == 0:
        pytest.skip("root opens any folder")
    monkeypatch.setattr(activity_ranking.logger, "exception", lambda *_args: None)
    projects, own = agent_priorities_files("lead", workspace=Path(config.WORKSPACE), db=db)
    own.parent.mkdir(parents=True)
    own.write_text("1. The lead's own line\n")
    [key] = _tasks(db, 1)
    shut = {"every agent's folder": own.parents[2], "the lead's": own.parent, "the project's": projects.parent,
            "a file": own}.get(closed)
    if shut is None:
        own.write_bytes(b"\xff\xfe\xff")
    else:
        mode = shut.stat().st_mode
        shut.chmod(0)
    unopened = "a priorities file could not be opened"
    try:
        assert sweep() == [] and unopened in _arrivals(rank)
        [(summary, details)] = _notes(db)
        assert details["new_keys"] == [key] and text.ARRIVALS_NOTE not in summary
        for to in ("later", "today", "clear"):  # the ordinary read gives a version and opens no priorities
            said = rank("place", key=_shown(rank, key), place=to, reason=WHY if to != "clear" else None)
            assert said == text.PLACE_UNCHECKED
        assert db.execute("SELECT COUNT(*) FROM ask_places").fetchone()[0] == 0
    finally:
        if shut is not None:
            shut.chmod(mode)
    own.write_text("1. The lead's own line\n")
    assert sweep(minutes=2) == ["lead"]
    assert "Ship the release" in (page := rank("read", review=True)) and "The lead's own line" in page
    assert rank("place", key=_shown(rank, key), place="later", reason=WHY).startswith(f"Placed: {key} is in Later.")


def test_an_open_review_says_when_the_leads_own_priorities_cannot_be_opened(db, sweep, rank):  # noqa: F811
    if os.geteuid() == 0:
        pytest.skip("root opens any folder")
    from infra import config
    from registry.priorities_ownership import agent_priorities_files

    _tasks(db, 1)
    assert sweep() == ["lead"]
    own = agent_priorities_files("lead", workspace=Path(config.WORKSPACE), db=db)[1]
    own.parent.mkdir(parents=True)
    agents = own.parents[2]
    agents.chmod(0)
    try:
        assert "a priorities file could not be opened" in rank("read", review=True)
    finally:
        agents.chmod(0o700)
    assert "Ship the release" in rank("read", review=True)


def test_notes_that_name_only_drafts_are_read_once(db, sweep, rank):  # noqa: F811
    """The note doesn't ask for a read that would be empty, and one made anyway covers it for good."""
    draft = _draft(db)
    sweep()
    [(summary, details)] = _notes(db)
    assert details["new_keys"] == [draft] and text.ARRIVALS_NOTE not in summary
    assert _arrivals(rank) == text.NO_ARRIVALS
    covered = _stored(db)
    assert covered.arrivals_upto and covered.arrivals_pages is None
    assert ask_arrivals.noted(db, "lead", "project", after=covered.arrivals_upto, through=None)[1] == []
    assert _arrivals(rank) == text.NO_ARRIVALS and _stored(db) == covered
    new = _tasks(db, 1)
    sweep(minutes=1)
    assert _asks(_read_all(rank)) == new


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
    noted = [row["key"] for row in listed(db, USER, None)]
    keys = sorted(key for key in noted if not key.startswith("draft:"))
    assert len(keys) < len(noted)
    db.execute("INSERT INTO activity_rank_nudges(user_id,scope,last_enqueued_at) VALUES (?,'workspace','2026-01-01')",
               (USER,))
    append_thread_context_note(db, thread_id="agent", summary="new",
                               details=ask_arrivals.note_details("workspace", noted))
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
