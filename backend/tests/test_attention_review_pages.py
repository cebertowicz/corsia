"""What a lead reads when it reviews the person's Later: ``attention_rank`` read with ``review: true``.

Each review is opened by the runner's own sweep and each ask is raised by its real producer, so a
page holds what a lead would be shown in use.
"""

from __future__ import annotations

import asyncio
import re

import pytest

from core.token_estimation import _estimate_tokens
from core.tool_result_projection import HARNESS_TOOL_RESULT_BUDGET_TOKENS
from plans import ask_review, service
from prompts import ask_review as text
from tests.test_agent_later_asks import ASKS, _decision_ask, _node_op, _park, _task_ask
from tests.test_ask_review import sweep  # noqa: F401
from tests.test_conductor_api_words import scene  # noqa: F401
from tests.test_instruction_owners import workspace  # noqa: F401
from tests.test_later_pile_lead import WHY, _day, _draft, _due, _his, rank, unreadable_drafts  # noqa: F401
from tests.test_later_pile_places import _add_user_task, db, person  # noqa: F401

KEY = re.compile(r"^(\d+)\. key ([^,]+), (\w+), \"(.*?)\", age (.*?), place (.*?), (?:text|no text)", re.M)


def _review(rank, page=None) -> str:  # noqa: F811
    return rank("read", review=True, page=page)


def _read_all(rank, between=lambda page: None) -> list[str]:  # noqa: F811
    """Every page of the open review, each call asking only for the next one."""
    pages: list[str] = []
    while not pages or not pages[-1].endswith(text.PAGE_LAST):
        pages.append(_review(rank))
        assert len(pages) < 200
        between(pages[-1])
    return pages


def _keys(page: str) -> list[str]:
    return [found[1] for found in KEY.findall(page)]


def _tasks(db, count: int, words: int = 60) -> list[str]:  # noqa: F811
    plan_id = service.ensure_plan("thread", "owner", db=db).id
    made = [_add_user_task(db, plan_id, title=f"Ask {n}",
                           description=f"Reason {n}. {'word ' * words}Already tried: the form.")
            for n in range(count)]
    db.commit()
    return [f"task:{one['node']['id']}" for one in made]


def _state(db) -> ask_review.Review:  # noqa: F811
    return ask_review.stored(db, "user", "project")


def test_a_review_reads_the_priorities_then_every_kind_of_ask_with_its_own_text(db, sweep, rank):  # noqa: F811
    keys = [make(db)["key"] for make in ASKS.values()]
    assert sweep() == ["lead"]
    first, asks = _read_all(rank)
    assert re.match(r"Today is \d{4}-\d\d-\d\d in the person's time zone\.\nPriorities \(page 1 of 2\):\n", first)
    assert "1. Ship the release" in first and first.endswith("next page: 2 (not done: read it next)")
    assert asks.startswith("Asks (page 2 of 2):\n") and asks.endswith("\nlast page")
    assert sorted(key.split("@")[0] for key in _keys(asks)) == sorted(keys)
    assert "Sign it at the bank." in asks  # a task's description
    assert "Options: " in asks and "Recommendation: " in asks  # a decision's own words
    assert text.PAGE_NO_TEXT not in asks  # a review's request is its text
    assert _state(db).review_lead is None and _review(rank) == text.NO_REVIEW


@pytest.mark.parametrize("count", [3, 60, 300])
def test_every_ask_is_read_whole_exactly_once_while_the_lead_moves_them(db, sweep, rank, count):  # noqa: F811
    keys = _tasks(db, count)
    sweep()

    def move(page):
        for key in _keys(page)[::3]:
            assert rank("place", key=key, place="later", reason=WHY).startswith("Placed: ")
    pages = _read_all(rank, move)
    read = [key.split("@")[0] for page in pages for key in _keys(page)]
    assert read == keys  # oldest first, none missed or repeated
    for n, page in enumerate(pages, 1):
        assert _estimate_tokens(page) <= HARNESS_TOOL_RESULT_BUDGET_TOKENS
        assert f"(page {n} of {len(pages)})" in page
    joined = "\n".join(pages)
    assert all(joined.count(f'text: "Reason {n}. word') == 1 for n in range(count))
    assert text.PAGE_CONTINUED not in joined


@pytest.mark.parametrize("body", ["blocker sentence number {n}. ", "x{n}y"], ids=["prose", "one unbroken run"])
def test_an_ask_longer_than_a_page_is_split_and_loses_nothing(body):
    """No producer writes one this long today, so the cutter is given it directly."""
    from plans import ask_pages

    whole = "".join(body.format(n=n) for n in range(4_000)).strip()
    blocks = [ask_pages.Block((ask_pages.ASKS, "1", "a"), "v", "key a@v", whole),
              ask_pages.Block((ask_pages.ASKS, "2", "b"), "v", "key b@v", "short")]
    marks, parts, number = [], [], 0
    while True:
        number += 1
        page = ask_pages.cut(blocks, marks, number)
        assert _estimate_tokens(page.lines) <= ask_pages.PAGE_TOKENS
        parts += re.findall(r'key a@v, text(?:, continued)?: "(.*)"', page.lines)
        if page.after is None:
            break
        marks.append(page.after)
    assert "".join(parts).replace(" ", "") == whole.replace(" ", "")
    assert len(parts) > 1 and "key b@v" in page.lines and page.of == number


def test_an_ask_that_leaves_is_skipped_and_one_that_arrives_joins_the_end(db, sweep, rank):  # noqa: F811
    keys = _tasks(db, 60)
    sweep()
    _review(rank)
    first = _review(rank)
    gone = keys[len(_keys(first))]  # the ask the next page would have begun with
    from tests.test_agent_later_asks import PERSON, _node_op
    _node_op(db, service.ensure_plan("thread", "owner", db=db).id, gone.split(":")[1], "mark_done", PERSON)
    new = _tasks(db, 1)
    rest = _read_all(rank)
    read = [key.split("@")[0] for page in [first, *rest] for key in _keys(page)]
    assert read == [key for key in keys if key != gone] + new


def test_a_page_read_again_is_the_same_and_names_the_next_unread_one(db, sweep, rank):  # noqa: F811
    _tasks(db, 60)
    sweep()
    _review(rank)
    second = _review(rank)
    third = _review(rank)
    again = _review(rank, page=2)
    assert _keys(again) == _keys(second) and again.endswith("next page: 4 (not done: read it next)")
    assert _review(rank, page=9) == text.PAGE_AHEAD.format(page=9, next=4)
    assert not set(_keys(third)) & set(_keys(second))


@pytest.mark.parametrize("asked,most", [({"review": True}, 1), ({"arrivals": True}, 1), ({}, 3)])
def test_pages_asked_for_together_are_read_in_turn(monkeypatch, asked, most):
    """Read side by side, each would build the same page; a plain read has no page to wait for."""
    from tools import attention_rank

    running = seen = 0

    async def read(_run, thread_id, *_args):
        nonlocal running, seen
        running += 1
        seen = max(seen, running)
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        running -= 1
        return thread_id

    async def context(kwargs, _require):
        return kwargs["who"], {}
    monkeypatch.setattr(attention_rank, "run_in_db", read)
    monkeypatch.setattr(attention_rank, "read_context", context)

    async def together(*leads):
        tool = attention_rank.AttentionRankTool()
        return await asyncio.gather(*(tool.execute(operation="read", who=who, **asked) for who in leads))
    assert asyncio.run(together("lead", "lead", "lead")) == ["lead"] * 3 and seen == most
    running = seen = 0
    asyncio.run(together("lead", "other", "agent"))
    assert seen == 3 and not attention_rank._page_locks  # one lead never waits for another


@pytest.mark.parametrize("sweeps", ["Today emptied", "a new lead"])
def test_a_page_stands_when_the_sweep_writes_beside_it_and_goes_with_a_new_lead(  # noqa: F811
        db, sweep, rank, monkeypatch, sweeps):
    from tools import attention_review

    _tasks(db, 60)
    sweep()
    record = attention_review._record

    def meanwhile(*args):
        db.execute("UPDATE activity_rank_nudges SET today_empty=1" if sweeps == "Today emptied"
                   else "UPDATE activity_rank_nudges SET review_lead='other'")
        db.commit()
        return record(*args)
    monkeypatch.setattr(attention_review, "_record", meanwhile)
    if sweeps == "Today emptied":
        assert "(page 1 of" in _review(rank) and "(page 2 of" in _review(rank)
    else:
        assert _review(rank) == text.NO_REVIEW and _state(db).review_pages is None


def test_a_draft_is_never_on_a_review_page_nor_counted_as_read(db, sweep, rank, unreadable_drafts):  # noqa: F811
    draft = _draft(db)
    unreadable_drafts()  # so a page of other asks never opens one
    assert sweep() == []  # a list of drafts alone opens no review
    key = _task_ask(db)["key"]
    assert sweep(minutes=1) == ["lead"]
    pages = _read_all(rank)
    assert [one.split("@")[0] for page in pages for one in _keys(page)] == [key] and draft not in "\n".join(pages)
    assert draft not in _state(db).review_basis and key in _state(db).review_basis


def test_a_priorities_file_that_links_out_of_its_place_is_never_read(db, sweep, rank, tmp_path):  # noqa: F811
    """A page would hand its lead whatever the link points at."""
    _tasks(db, 1)
    sweep()
    secret = tmp_path / "secret.md"
    secret.write_text("SECRET words\n")
    file = rank.priorities("lead")
    file.unlink()
    file.symlink_to(secret)
    for answer in (_review(rank), rank("read", arrivals=True)):
        assert answer == text.NO_PRIORITIES and "SECRET" not in answer


@pytest.mark.parametrize("linked", ["file", "folder"])
def test_another_agents_priorities_are_never_read_through_a_link(db, sweep, rank, linked):  # noqa: F811
    """Its target is a priorities location too, but not this lead's."""
    _tasks(db, 1)
    sweep()
    own, other = sweep.priorities, sweep.priorities.parents[2] / "other" / "context" / "PRIORITIES.md"
    if own.parents[2].name != ".threads":
        other = own.parents[1] / ".threads" / "other" / "context" / "PRIORITIES.md"
    other.parent.mkdir(parents=True)
    other.write_text("1. The other agent's own work\n")
    own.unlink()
    if linked == "file":
        own.symlink_to(other)
    else:
        own.parent.rmdir()
        own.parent.symlink_to(other.parent, target_is_directory=True)
    assert rank("read", review=True) == text.NO_PRIORITIES


def test_a_link_put_in_place_as_the_file_is_opened_is_not_read(db, sweep, rank, monkeypatch):  # noqa: F811
    """The link is there for the open and every look at the file after it, and gone whenever the path is resolved."""
    import os
    from pathlib import Path

    _tasks(db, 1)
    sweep()
    own = sweep.priorities
    folder, kept, away = own.parent, own.parent.with_name("kept"), own.parents[1] / "away"
    away.mkdir()
    (away / own.name).write_text("1. The other agent's own work\n")
    opened, resolved, swaps = os.open, Path.resolve, []

    def link():
        if not folder.is_symlink():
            folder.rename(kept)
            folder.symlink_to(away, target_is_directory=True)

    def unlink():
        if folder.is_symlink():
            folder.unlink()
            kept.rename(folder)

    def swapped(path, *args, **kwargs):
        if os.path.basename(path) in (folder.name, own.name):
            swaps.append(path)
            link()
        return opened(path, *args, **kwargs)

    def put_back(path, *args, **kwargs):
        unlink()
        try:
            return resolved(path, *args, **kwargs)
        finally:
            if swaps:
                link()

    with monkeypatch.context() as racing:
        racing.setattr(os, "open", swapped)
        racing.setattr(os, "supports_dir_fd", os.supports_dir_fd | {swapped})
        racing.setattr(Path, "resolve", put_back)
        answer = rank("read", review=True)
    assert swaps and answer == text.PAGE_FAILED.format(page=1, cause="a priorities file could not be opened")
    unlink()
    assert "1. Ship the release" in _review(rank)


@pytest.mark.parametrize("linked", ["file", "folder"])
def test_a_priorities_link_that_loops_counts_as_no_file(db, sweep, rank, linked):  # noqa: F811
    """It opens nothing, and the sweep that runs every minute goes on (its fixture fails on any error)."""
    from datetime import datetime, timezone
    from pathlib import Path

    from infra import config
    from registry.priorities_ownership import priorities_written_after

    _tasks(db, 1)
    assert sweep() == ["lead"]
    own = sweep.priorities
    own.unlink()
    if linked == "folder":
        own.parent.rmdir()
    loop = own if linked == "file" else own.parent
    loop.symlink_to(loop)
    assert sweep(days=8) == [] and rank("read", review=True) == text.NO_PRIORITIES
    long_ago = datetime(2000, 1, 1, tzinfo=timezone.utc)
    assert priorities_written_after("lead", long_ago, workspace=Path(config.WORKSPACE), db=db) == []


def test_a_page_never_gives_old_words_a_new_version(scene, monkeypatch):  # noqa: F811
    """An edit that lands between the two reads is seen by both or by neither."""
    import sqlite3

    from tests.test_conductor_api_words import USER
    from tools import attention_review

    db = scene["db"]
    path = db.execute("PRAGMA database_list").fetchone()["file"]
    db.execute("UPDATE projects SET conductor_thread_id=NULL")
    db.commit()
    read, edited = attention_review.read_asks, []

    def edit_first(*args):
        if not edited:
            other = sqlite3.connect(path)  # another writer: get_db would hand back the reader's own connection
            edited.append(other.execute("UPDATE plan_nodes SET description='New words' WHERE title='PLAIN errand'").rowcount)
            other.commit()
            other.close()
        return read(*args)
    monkeypatch.setattr(attention_review, "read_asks", edit_first)

    def errand():
        [one] = [one for one in attention_review.read_list(db, "agent", USER, None).asks if "PLAIN errand" in one.head]
        return one
    before, after = errand(), errand()
    assert edited == [1] and "New words" not in before.body and after.body == "New words"
    assert before.version != after.version == read(db, USER, [after.order[-1]])[after.order[-1]].version


def test_set_waits_for_the_pages_and_place_says_to_go_on(db, sweep, rank):  # noqa: F811
    [key, *_] = _tasks(db, 3)
    sweep()
    order = [{"key": key, "reason": "First"}]
    assert not rank("set", items=order).startswith("Error")  # the review isn't started
    first = _review(rank)
    assert first.endswith("next page: 2 (not done: read it next)")
    assert rank("set", items=order) == (
        "Error: `set` replaces the whole order, and you haven't read page 2 of this review yet. "
        "Read it first, or use `place` for one ask.")
    assert rank("place", key=key, place="nowhere", reason=WHY).endswith(" Continue with read.")
    asks = _review(rank)
    shown = next(one for one in _keys(asks) if one.startswith(key))
    assert rank("place", key=shown, place="later", reason=WHY) == f"Placed: {key} is in Later."
    assert not rank("set", items=order).startswith("Error")


def test_each_ask_says_where_it_sits_and_whose_choice_that_is(db, sweep, rank):  # noqa: F811
    default, his_later, his_until, dated = _tasks(db, 4, words=1)
    parked = _task_ask(db)
    under_parked = _decision_ask(db, item_parked=True)  # no count shows it, so the lead must
    _his(db, his_later, "later")
    _his(db, his_until, "later", until=_day(5))
    _due(db, dated, _day(9))
    _park(db, parked)
    sweep()
    places = {found[1].split("@")[0]: found[5] for found in KEY.findall(_read_all(rank)[-1])}
    assert places == {
        default: "Today (default)",
        his_later: "Later (the person set this aside)",
        his_until: f"Later (the person set this aside until {_day(5)}), until {_day(5)}",
        dated: f"Later (waiting for its asker's date, {_day(9)}), due {_day(9)}",
        parked["key"]: "Later (its agent set this work aside and brings it back itself)",
        under_parked["key"]: "Later (its agent set this work aside and brings it back itself)",
    }


def test_no_page_is_served_without_a_review_or_a_priorities_file(db, sweep, rank):  # noqa: F811
    _tasks(db, 2)
    assert _review(rank) == text.NO_REVIEW
    sweep()
    sweep.priorities.unlink()
    assert _review(rank) == text.NO_PRIORITIES
    assert _review(rank) == text.NO_REVIEW and _state(db).review_lead is None


def test_a_priorities_file_that_cannot_be_opened_fails_the_page_and_changes_nothing(db, sweep, rank):  # noqa: F811
    _tasks(db, 2)
    sweep()
    before = _state(db)
    sweep.priorities.write_bytes(b"\xff\xfe\x00 not text")
    assert _review(rank) == text.PAGE_FAILED.format(page=1, cause="a priorities file could not be opened")
    assert _state(db) == before


def test_a_finished_review_covers_what_it_listed(db, sweep, rank):  # noqa: F811
    """The next review is due only for what changed since: these asks, read once, open nothing."""
    keys = _tasks(db, 3)
    sweep()
    for page in _read_all(rank):
        for key in _keys(page):
            rank("place", key=key, place="later", reason=WHY)
    assert {one.split("@")[0] for one in ask_review.json.loads(_state(db).review_basis)} == set(keys)
    assert sweep(minutes=1) == sweep(minutes=2) == []


def test_an_ask_that_changes_after_the_last_page_is_shown_again_as_it_is_refused(db, sweep, rank):  # noqa: F811
    """No page is left to go back to, and the plain read has no text, so the refusal is where the lead reads it."""
    ask = _task_ask(db)
    sweep()
    [shown] = _keys(_read_all(rank)[-1])
    words = "The oven waits on this. Already tried: the online form."
    _node_op(db, ask["plan"], ask["node"], "edit", description=words)
    assert _review(rank) == text.NO_REVIEW and "oven" not in rank("read")

    refused = rank("place", key=shown, place="later", reason=WHY)
    assert refused.endswith(f'text: "{words}"')
    [now] = _keys(refused)
    assert now != shown and rank("place", key=now, place="later", reason=WHY).startswith("Placed: ")


@pytest.mark.parametrize("sealed_by", ["project", "chat"])
def test_a_page_leaves_out_what_its_lead_may_not_read(scene, sealed_by, monkeypatch):  # noqa: F811
    """A sealed chat's asks, an open chat's ask on a sealed document, and a sealed owner's older request."""
    from pathlib import Path

    from infra import config
    from registry.ownership import rehome_artifact
    from registry.priorities_ownership import agent_priorities_files
    from tests.test_conductor_api_words import USER, _actor, _ask_review, _cloud_off, _document
    from tools import attention_place, attention_review

    db = scene["db"]
    db.execute("UPDATE projects SET conductor_thread_id=NULL")  # so the workspace agent places every ask
    db.commit()
    file = agent_priorities_files("agent", workspace=Path(config.WORKSPACE), db=db)[0]
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text("1. Ship the release\n")

    def ask(chat, project, document, reason):
        node = service.add_node(scene[chat], kind="task", title="Read step", acceptance_criteria="Read", db=db).id
        db.commit()
        _ask_review(db, scene[chat], node, document, _actor(chat, project), reason)
        db.commit()

    def page() -> str:
        return "\n".join(f"{one.head} {one.body}"
                         for one in attention_review.read_list(db, "agent", USER, None).asks)

    def refusals() -> str:
        """What a place with an old version answers for every ask, read or not."""
        return "\n".join(attention_place.place(db, "agent", USER, key=f"{row['key']}@00000000", to="later",
                                               until=None, reason=WHY)
                         for row in attention_review.listed(db, USER, None))

    handed = _document(db, scene["root"], "sealed", "alpha", "handed.md", "PLAIN handed over")
    ask("sealed", "beta", handed, "SEALED older request")
    [row] = db.execute("SELECT integration,type,external_id FROM artifact_identities WHERE id=?", (handed,)).fetchall()
    rehome_artifact(**dict(row), new_owner_thread_id="plain", actor_thread_id="sealed", authority="test",
                    reason="handed over", source_path="tests", db=db)
    db.commit()
    with monkeypatch.context() as before_the_rule:  # two open requests on one document: older data only
        before_the_rule.setattr("plans.one_open_ask.already_open", lambda *_args, **_kwargs: False)
        ask("plain", "alpha", handed, "PLAIN newer request")
    kept_there = _document(db, scene["root"], "plain", "beta", "kept.md", "Kept in the sealed project")
    ask("plain", "alpha", kept_there, "Words about a sealed document")

    before = page()
    assert "SEALED errand" in before and "PLAIN newer request / SEALED older request" in before
    assert "Words about a sealed document" in before and "SEALED errand" in refusals()
    if sealed_by == "project":
        _cloud_off(db)
    else:
        db.execute("UPDATE threads SET local_only=1 WHERE id IN ('sealed','worker','alpha-lead')")
        db.commit()
    [errand] = [row for row in attention_review.listed(db, USER, None) if row["title"] == "SEALED errand"]
    version = attention_review.read_asks(db, USER, [errand["key"]])[errand["key"]].version
    stored = [tuple(row) for row in db.execute("SELECT * FROM ask_places")]
    assert attention_place.place(db, "agent", USER, key=f"{errand['key']}@{version}", to="later", until=None,
                                 reason=WHY).startswith("Error: Unknown key ")  # its version alone moves nothing
    assert [tuple(row) for row in db.execute("SELECT * FROM ask_places")] == stored
    after = page()
    assert "SEALED" not in after and "PLAIN errand" in after
    assert "SEALED" not in refusals() and "PLAIN errand" in refusals()
    assert "PLAIN newer request / " in after  # the older request says why its words are missing
    assert ("Words about a sealed document" in after) is (sealed_by == "chat")
